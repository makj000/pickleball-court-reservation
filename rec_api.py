from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from urllib.request import Request, urlopen

from config import (
    COURT_PREFERENCE, COURT_SITE_ACTIVITY_IDS, EMAIL, EMAIL2, EMAIL3, FIREBASE_SIGN_IN_URL, PASSWORD,
    PASSWORD2, PASSWORD3, PARTICIPANT_USER_ID, PARTICIPANT_USER_ID2, PARTICIPANT_USER_ID3,
    SLOT_TIMES, STRIPE_PUBLISHABLE_KEY,
    _HHMM_TO_TIME_TEXT, _TIME_TEXT_TO_HHMMSS,
)
from state import (
    _normalize_court_number, _normalize_slot_records, _utc_now_iso,
    RESERVATION_CONFIRMATION_IMAGE_FIELDS, record_booking_history_from_reservations,
)

BOOKING_PAYMENT_ID_FIELDS = (
    "order_id",
    "invoice_number",
    "transaction_number",
    "facility_rental_id",
    "payment_id",
    "payment_intent_id",
)

_PENDING_CREDIT_RECONCILE_ATTEMPTS = 6
_PENDING_CREDIT_RECONCILE_DELAY_SECONDS = 1.0
_PENDING_CREDIT_RECONCILE_TIMEOUT_SECONDS = 2.0


def _configured_rec_accounts() -> list[dict[str, str | int]]:
    accounts: list[dict[str, str | int]] = []
    if EMAIL and PASSWORD:
        accounts.append({
            "index": 1,
            "email": EMAIL,
            "password": PASSWORD,
            "participant_user_id": PARTICIPANT_USER_ID,
        })
    if EMAIL2 and PASSWORD2:
        accounts.append({
            "index": 2,
            "email": EMAIL2,
            "password": PASSWORD2,
            "participant_user_id": PARTICIPANT_USER_ID2,
        })
    if EMAIL3 and PASSWORD3:
        accounts.append({
            "index": 3,
            "email": EMAIL3,
            "password": PASSWORD3,
            "participant_user_id": PARTICIPANT_USER_ID3,
        })
    return accounts


def _jwt_cache_keys(account_index: int = 1) -> tuple[str, str]:
    if account_index == 1:
        return "cached_jwt", "cached_jwt_expires_at"
    return f"cached_jwt_{account_index}", f"cached_jwt_{account_index}_expires_at"


def _get_cached_jwt(state: dict, account_index: int = 1) -> str | None:
    jwt_key, expires_key = _jwt_cache_keys(account_index)
    jwt = state.get(jwt_key)
    expires_at = state.get(expires_key)
    if not jwt or not expires_at:
        return None
    try:
        exp = datetime.fromisoformat(expires_at)
        if datetime.now(tz=timezone.utc) < exp - timedelta(minutes=2):
            return jwt
    except (ValueError, TypeError):
        pass
    return None


def _cache_jwt(state: dict, jwt: str, account_index: int = 1) -> None:
    jwt_key, expires_key = _jwt_cache_keys(account_index)
    state[jwt_key] = jwt
    state[expires_key] = (datetime.now(tz=timezone.utc) + timedelta(minutes=55)).isoformat()


def _firebase_login(account: dict[str, str | int] | None = None) -> str:
    """Return a fresh rec.us Bearer token via Firebase REST auth (~0.4 s, no browser)."""
    if account is None:
        account = {
            "email": EMAIL,
            "password": PASSWORD,
        }
    payload = json.dumps({
        "returnSecureToken": True,
        "email": account.get("email", ""),
        "password": account.get("password", ""),
        "clientType": "CLIENT_TYPE_WEB",
    }).encode()
    hdrs = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://www.rec.us/",
        "Origin": "https://www.rec.us",
    }
    req = Request(FIREBASE_SIGN_IN_URL, data=payload, headers=hdrs, method="POST")
    with urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())["idToken"]


def _rec_booking_sessions(state: dict) -> list[dict[str, str | int]]:
    sessions: list[dict[str, str | int]] = []
    for account in _configured_rec_accounts():
        account_index = int(account["index"])
        jwt = _get_cached_jwt(state, account_index)
        if not jwt:
            jwt = _firebase_login(account)
            _cache_jwt(state, jwt, account_index)
        participant_user_id = str(account.get("participant_user_id") or "")
        if not participant_user_id:
            participant_user_id = _rec_user_id(jwt)
        sessions.append({
            "account_index": account_index,
            "jwt": jwt,
            "participant_user_id": participant_user_id,
        })
    return sessions


def _rec_api(url: str, method: str = "GET", body=None, jwt: str = "", timeout: float = 15) -> tuple[int, dict]:
    from urllib.error import HTTPError
    data = json.dumps(body).encode() if body else None
    hdrs: dict[str, str] = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0",
    }
    if jwt:
        hdrs["Authorization"] = "Bearer " + jwt
    req = Request(url, data=data, headers=hdrs, method=method)
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read())
    except HTTPError as e:
        raw = e.read() or b""
        try:
            body_r: dict = json.loads(raw) if raw else {}
        except Exception:
            body_r = {"raw": raw.decode(errors="replace")[:300]}
        return e.code, body_r


def _rec_api_required(url: str, *, jwt: str) -> dict:
    status, body = _rec_api(url, jwt=jwt)
    if status != 200:
        raise RuntimeError(f"rec.us API failed [{status}]: {json.dumps(body)[:200]}")
    return body


def _rec_user_id(jwt: str) -> str:
    body = _rec_api_required("https://api.rec.us/v1/users/me", jwt=jwt)
    user = body.get("data") or body.get("user") or body
    user_id = user.get("id") if isinstance(user, dict) else None
    if not user_id:
        raise RuntimeError("rec.us user id not found")
    return user_id


def _slot_from_rec_reservation(reservation: dict, court: str, booking: dict | None = None) -> dict | None:
    time_range = reservation.get("reservationTimestampRange")
    if not isinstance(time_range, list) or not time_range:
        return None
    start_text = str(time_range[0])
    parts = start_text.split()
    if len(parts) < 2:
        return None
    date_text, time_text = parts[0], parts[1]
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_text):
        return None
    slot_time = _HHMM_TO_TIME_TEXT.get(time_text[:5])
    if slot_time is None:
        return None
    slot = {
        "date": date_text,
        "time": slot_time,
        "court": court,
        "reservation_id": reservation.get("id"),
        "facility_rental_id": reservation.get("facilityRentalId"),
    }
    if booking and booking.get("id"):
        slot["booking_id"] = booking.get("id")
    if booking:
        slot.update(_booking_payment_identifiers({"booking": {"response": {"body": {"data": booking}}}}))
    return slot


def _extract_my_reservations_from_rec_bookings(page: dict) -> list[dict]:
    included = page.get("included") if isinstance(page, dict) else {}
    included = included if isinstance(included, dict) else {}
    reservations = [
        r for r in included.get("reservations", [])
        if isinstance(r, dict) and not r.get("canceledAt")
    ]
    sites = {
        s.get("id"): s
        for s in included.get("sites", [])
        if isinstance(s, dict) and s.get("id")
    }
    reservation_site_ids = included.get("reservationSiteIds") or {}
    if not isinstance(reservation_site_ids, dict):
        reservation_site_ids = {}

    reservations_by_id = {r.get("id"): r for r in reservations if r.get("id")}
    reservations_by_facility: dict[str, list[dict]] = {}
    for reservation in reservations:
        facility_id = reservation.get("facilityRentalId")
        if facility_id:
            reservations_by_facility.setdefault(facility_id, []).append(reservation)

    slots = []
    bookings = page.get("data", []) if isinstance(page, dict) else []
    for booking in bookings:
        if not isinstance(booking, dict):
            continue
        if booking.get("status") != "confirmed" or booking.get("canceledAt"):
            continue
        matching_reservations = []
        linked_reservation_id = booking.get("linkedReservationId")
        if linked_reservation_id and linked_reservation_id in reservations_by_id:
            matching_reservations.append(reservations_by_id[linked_reservation_id])
        facility_id = booking.get("facilityRentalId")
        if facility_id:
            matching_reservations.extend(reservations_by_facility.get(facility_id, []))

        seen_reservations: set[str] = set()
        for reservation in matching_reservations:
            reservation_id = reservation.get("id")
            if reservation_id in seen_reservations:
                continue
            if reservation_id:
                seen_reservations.add(reservation_id)
            site_ids = reservation_site_ids.get(reservation_id, []) if reservation_id else []
            for site_id in site_ids:
                site = sites.get(site_id) or {}
                court = _normalize_court_number(site.get("courtNumber") or site.get("name"))
                if not court:
                    continue
                slot = _slot_from_rec_reservation(reservation, court, booking)
                if slot and slot["date"] >= date.today().isoformat():
                    slots.append(slot)
    return _normalize_slot_records(
        slots,
        expand_legacy=False,
        preserve_fields=(
            "booking_id", "reservation_id", "facility_rental_id",
            *BOOKING_PAYMENT_ID_FIELDS, *RESERVATION_CONFIRMATION_IMAGE_FIELDS,
        ),
    )


def _merge_booking_detail_reservations(page: dict, jwt: str) -> None:
    """The bookings list returns one reservation per booking; multi-hour bookings only list every hour in the detail."""
    included = page.get("included")
    if not isinstance(included, dict):
        return
    for booking in page.get("data", []) or []:
        if not isinstance(booking, dict) or booking.get("status") != "confirmed" or booking.get("timeStatus") != "future":
            continue
        status, body = _rec_api(f"https://api.rec.us/v1/bookings/{booking.get('id')}", jwt=jwt)
        detail = body.get("included") if status == 200 and isinstance(body, dict) else None
        if not isinstance(detail, dict):
            continue
        known = {r.get("id") for r in included.setdefault("reservations", [])}
        included["reservations"].extend(r for r in detail.get("reservations", []) if r.get("id") not in known)
        known_sites = {s.get("id") for s in included.setdefault("sites", [])}
        included["sites"].extend(s for s in detail.get("sites", []) if s.get("id") not in known_sites)
        included.setdefault("reservationSiteIds", {}).update(detail.get("reservationSiteIds") or {})


def fetch_rec_my_reservations(
    jwt: str | None = None,
    *,
    account_index: int | None = None,
    account_email: str | None = None,
) -> list[dict]:
    jwt = jwt or _firebase_login()
    user_id = _rec_user_id(jwt)
    all_slots: list[dict] = []
    page_num = 1
    page_size = 100
    while True:
        query = f"pg[num]={page_num}&pg[size]={page_size}"
        page = _rec_api_required(
            f"https://api.rec.us/v1/users/{user_id}/bookings?{query}",
            jwt=jwt,
        )
        _merge_booking_detail_reservations(page, jwt)
        all_slots.extend(_extract_my_reservations_from_rec_bookings(page))
        pg = ((page.get("meta") or {}).get("pg") or {}) if isinstance(page, dict) else {}
        total = int(pg.get("totalResults") or len(page.get("data", []) or []))
        size = int(pg.get("size") or page_size)
        num = int(pg.get("num") or page_num)
        if num * size >= total:
            break
        page_num += 1

    order = {time_text: idx for idx, time_text in enumerate(SLOT_TIMES)}
    court_order = {court: idx for idx, court in enumerate(COURT_PREFERENCE)}
    normalized = _normalize_slot_records(
        all_slots,
        expand_legacy=False,
        preserve_fields=(
            "booking_id", "reservation_id", "facility_rental_id",
            *BOOKING_PAYMENT_ID_FIELDS, *RESERVATION_CONFIRMATION_IMAGE_FIELDS,
        ),
    )
    for slot in normalized:
        if account_index is not None:
            slot["account_index"] = account_index
        if account_email:
            slot["account_email"] = account_email
    return sorted(
        normalized,
        key=lambda s: (
            s["date"],
            order.get(s["time"], len(order)),
            court_order.get(s["court"], len(court_order)),
        ),
    )


def sync_rec_my_reservations(state: dict, *, strict: bool = False) -> bool:
    accounts = _configured_rec_accounts()
    existing_by_booking_id = {
        str(slot.get("booking_id")): slot
        for slot in state.get("my_reservations") or []
        if isinstance(slot, dict) and slot.get("booking_id")
    }
    all_slots: list[dict] = []
    try:
        if len(accounts) <= 1:
            all_slots = fetch_rec_my_reservations()
        else:
            for account in accounts:
                account_index = int(account["index"])
                jwt = _get_cached_jwt(state, account_index)
                if not jwt:
                    jwt = _firebase_login(account)
                    _cache_jwt(state, jwt, account_index)
                all_slots.extend(
                    fetch_rec_my_reservations(
                        jwt,
                        account_index=account_index,
                        account_email=str(account.get("email") or ""),
                    )
                )
    except Exception as exc:
        print(f"rec.us reservations sync failed: {exc}")
        if strict:
            raise
        return False

    for slot in all_slots:
        existing = existing_by_booking_id.get(str(slot.get("booking_id")))
        if not existing:
            continue
        for field in ("invoice_number", *RESERVATION_CONFIRMATION_IMAGE_FIELDS):
            if not slot.get(field) and existing.get(field):
                slot[field] = existing[field]

    state["my_reservations"] = _normalize_slot_records(
        all_slots,
        expand_legacy=False,
        preserve_fields=(
            "account_index", "account_email", "booking_id", "reservation_id", "facility_rental_id",
            *BOOKING_PAYMENT_ID_FIELDS, *RESERVATION_CONFIRMATION_IMAGE_FIELDS,
        ),
    )
    state["my_reservations_synced_at"] = _utc_now_iso()
    state["my_reservations_source"] = "rec.us"
    record_booking_history_from_reservations(state)
    return True


def cancel_booking_api(jwt: str, booking_id: str, transaction_log: dict | None = None) -> tuple[bool, dict]:
    if transaction_log is None:
        transaction_log = {}
    url = f"https://api.rec.us/v1/bookings/{booking_id}/cancel"
    status, body = _rec_api(url, method="POST", jwt=jwt)
    transaction_log["cancel"] = {
        "request": {"method": "POST", "url": url},
        "response": {"status": status, "body": body},
    }
    return status in (200, 201), body


def _stripe_confirm_payment_intent(pi_id: str, client_secret: str, pm_id: str) -> tuple[int, dict]:
    """Confirm a Stripe PaymentIntent using rec.us's publishable key (mirrors Stripe.js flow)."""
    from urllib.error import HTTPError
    from urllib.parse import urlencode
    body = urlencode({
        "client_secret": client_secret,
        "payment_method": pm_id,
        "return_url": "https://www.rec.us/foster-city",
    }).encode()
    req = Request(
        f"https://api.stripe.com/v1/payment_intents/{pi_id}/confirm",
        data=body,
        headers={
            "Authorization": f"Bearer {STRIPE_PUBLISHABLE_KEY}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    try:
        with urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except HTTPError as e:
        raw = e.read() or b""
        try:
            body_r: dict = json.loads(raw) if raw else {}
        except Exception:
            body_r = {"raw": raw.decode(errors="replace")[:500]}
        return e.code, body_r


def _saved_card(jwt: str, user_id: str) -> dict | None:
    status, body = _rec_api(f"https://api.rec.us/v1/users/{user_id}/payment-methods", jwt=jwt)
    if status != 200:
        print(f"  Saved card lookup failed [{status}]")
        return None
    for method in body.get("data") or []:
        if method.get("archivedAt") or method.get("isTransient"):
            continue
        display = method.get("displayData") or {}
        if display.get("type") != "card" and not display.get("brand"):
            continue
        expires = method.get("expiresAt")
        if expires and datetime.fromisoformat(expires.replace("Z", "+00:00")) <= datetime.now(timezone.utc):
            continue
        if method.get("id") and (method.get("referenceId") or "").startswith("pm_"):
            return method
    return None


def _checkout_version(order: dict) -> int | None:
    stamps = [order.get("updatedAt")] + [i.get("updatedAt") for i in order.get("items") or []]
    millis = [
        int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() * 1000)
        for v in stamps if v
    ]
    return max(millis) if millis else None


def _first_string(value, *paths: tuple[str, ...]) -> str | None:
    for path in paths:
        current = value
        for part in path:
            if isinstance(current, dict):
                current = current.get(part)
            elif isinstance(current, list):
                try:
                    current = current[int(part)]
                except (ValueError, IndexError):
                    current = None
            else:
                current = None
            if current is None:
                break
        if isinstance(current, str) and current:
            return current
        if isinstance(current, (int, float)):
            return str(current)
    return None


def _booking_payment_identifiers(transaction_log: dict) -> dict[str, str]:
    booking_body = ((transaction_log.get("booking") or {}).get("response") or {}).get("body") or {}
    reservation_body = ((transaction_log.get("reservation") or {}).get("response") or {}).get("body") or {}
    payment_body = ((transaction_log.get("payment") or {}).get("response") or {}).get("body") or {}
    stripe_body = (transaction_log.get("stripe_confirm") or {}).get("body") or {}
    payment = _first_string(
        payment_body,
        ("included", "payments", "0", "id"),
        ("data", "paymentId"),
        ("data", "payment", "id"),
        ("payment", "id"),
    ) or _first_string(booking_body, ("data", "paymentId"), ("paymentId",), ("data", "payment", "id"))
    payment_intent = _first_string(
        payment_body,
        ("included", "payments", "0", "gatewayData", "paymentIntentId"),
        ("data", "paymentIntentId"),
    ) or _first_string(
        booking_body,
        ("data", "paymentIntentId"),
        ("data", "gatewayData", "paymentIntentId"),
        ("paymentIntentId",),
        ("gatewayData", "paymentIntentId"),
    ) or _first_string(stripe_body, ("id",))
    transaction_number = _first_string(
        payment_body,
        ("data", "transactionNumber"),
        ("data", "transactionId"),
        ("data", "transaction_id"),
        ("included", "payments", "0", "transactionNumber"),
        ("included", "payments", "0", "transactionId"),
        ("included", "payments", "0", "gatewayData", "chargeId"),
    ) or _first_string(
        booking_body,
        ("data", "transactionNumber"),
        ("data", "transactionId"),
        ("data", "transaction_id"),
        ("data", "gatewayData", "chargeId"),
        ("transactionNumber",),
        ("transactionId",),
        ("transaction_id",),
        ("gatewayData", "chargeId"),
    ) or payment_intent or payment
    identifiers = {
        "order_id": _first_string(reservation_body, ("data", "id"), ("id",)) or _first_string(
            booking_body,
            ("data", "orderId"),
            ("data", "order", "id"),
            ("orderId",),
            ("order", "id"),
        ),
        "invoice_number": _first_string(
            reservation_body,
            ("data", "invoiceNumber"),
            ("data", "invoice_number"),
            ("data", "orderNumber"),
            ("data", "number"),
            ("invoiceNumber",),
            ("orderNumber",),
        ) or _first_string(
            booking_body,
            ("data", "invoiceNumber"),
            ("data", "invoice_number"),
            ("data", "orderNumber"),
            ("data", "number"),
            ("invoiceNumber",),
            ("orderNumber",),
        ),
        "payment_id": payment,
        "payment_intent_id": payment_intent,
        "transaction_number": transaction_number,
        "facility_rental_id": _first_string(
            reservation_body,
            ("data", "facilityRentalId"),
            ("data", "facility_rental_id"),
            ("facilityRentalId",),
            ("facility_rental_id",),
        ) or _first_string(
            booking_body,
            ("data", "facilityRentalId"),
            ("data", "facility_rental_id"),
            ("facilityRentalId",),
            ("facility_rental_id",),
        ),
    }
    return {key: value for key, value in identifiers.items() if value}


def _order_booking_id(order: dict, date_str: str, time_str: str, court: str) -> str | None:
    expected_start = f"{date_str} {time_str}"
    expected_site = f"Court {court} - Pickleball"
    for item in order.get("items") or []:
        details = item.get("details") or {}
        timestamp_range = details.get("timestampRange") or []
        sites = details.get("sites") or []
        if (
            timestamp_range
            and timestamp_range[0] == expected_start
            and any(site.get("name") == expected_site for site in sites)
        ):
            return details.get("bookingId")
    return None


def _reconcile_pending_credit_booking(jwt: str, booking_id: str, transaction_log: dict) -> bool:
    url = f"https://api.rec.us/v1/bookings/{booking_id}"
    attempts = []
    for attempt_num in range(1, _PENDING_CREDIT_RECONCILE_ATTEMPTS + 1):
        if attempt_num > 1:
            time.sleep(_PENDING_CREDIT_RECONCILE_DELAY_SECONDS)
        try:
            status, body = _rec_api(
                url,
                jwt=jwt,
                timeout=_PENDING_CREDIT_RECONCILE_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            attempts.append({
                "attempt": attempt_num,
                "error": f"{type(exc).__name__}: {exc}",
            })
            print(f"  Pending credit booking check {attempt_num} failed: {exc}")
            continue
        booking = ((body.get("data") or {}).get("booking") or {}) if isinstance(body, dict) else {}
        booking_status = str(booking.get("status") or "").lower()
        attempts.append({
            "attempt": attempt_num,
            "http_status": status,
            "booking_status": booking_status,
            "canceled_at": booking.get("canceledAt"),
        })
        transaction_log["booking"] = {
            "request": {"method": "GET", "url": url},
            "response": {"status": status, "body": body},
        }
        if status == 200 and booking_status == "confirmed" and not booking.get("canceledAt"):
            transaction_log["verification"]["attempts"] = attempts
            return True
    transaction_log["verification"]["attempts"] = attempts
    return False


def book_slot_api(
    jwt: str,
    target_date: date,
    time_text: str,
    court: str,
    transaction_log: dict | None = None,
    participant_user_id: str | None = None,
) -> bool:
    """Book a court fully via API (no browser)."""
    if transaction_log is None:
        transaction_log = {}

    time_str = _TIME_TEXT_TO_HHMMSS.get(time_text)
    if not time_str:
        print(f"  book_slot_api: unknown time_text '{time_text}'")
        transaction_log["error"] = f"Unknown time_text: {time_text}"
        return False

    site_activity_id = COURT_SITE_ACTIVITY_IDS.get(court)
    if not site_activity_id:
        print(f"  book_slot_api: unknown court '{court}'")
        transaction_log["error"] = f"Unknown court: {court}"
        return False

    date_str = target_date.isoformat()
    start_dt = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M:%S")
    end_str = (start_dt + timedelta(hours=1)).strftime("%H:%M:%S")
    reservation_url = "https://api.rec.us/v1/reservations"
    participant_id = participant_user_id or PARTICIPANT_USER_ID or _rec_user_id(jwt)
    reservation_body = {
        "customerUserId": participant_id,
        "siteActivityIds": [site_activity_id],
        "from": {"date": date_str, "time": time_str},
        "participantUserId": participant_id,
        "to": {"date": date_str, "time": end_str},
    }

    print(f"  Booking Court {court} {date_str} {time_text} via API…")
    s, order = _rec_api(
        reservation_url,
        method="POST",
        body=reservation_body,
        jwt=jwt,
    )
    transaction_log["reservation"] = {
        "request": {
            "method": "POST",
            "url": reservation_url,
            "body": reservation_body,
        },
        "response": {"status": s, "body": order},
    }
    if s == 422 and order.get("type") == "E_INVALID_BODY":
        # customerUserId was added from the web app's code without confirming rec.us requires it.
        fallback_body = {k: v for k, v in reservation_body.items() if k != "customerUserId"}
        print("  Invalid body; retrying without customerUserId…")
        s, order = _rec_api(
            reservation_url,
            method="POST",
            body=fallback_body,
            jwt=jwt,
        )
        transaction_log["reservation_fallback"] = {
            "request": {"method": "POST", "url": reservation_url, "body": fallback_body},
            "response": {"status": s, "body": order},
        }
    if s not in (200, 201):
        print(f"  API booking failed [{s}]: {json.dumps(order)[:200]}")
        return False

    od = order.get("data", order)
    order_id: str = od["id"]
    total: int = od.get("totalAmountRemaining", od.get("total", 0))
    max_credit: int = od.get("maxCreditAdjustmentAllowed", 0)
    credit_to_apply = min(max_credit, total)
    remaining = total - credit_to_apply
    print(f"  Order {order_id[:8]} | ${total/100:.2f} | credit: ${max_credit/100:.2f} | card: ${remaining/100:.2f}")

    payments = []
    if credit_to_apply > 0:
        payments.append({"paymentMethodType": "organization-credit", "amountCents": credit_to_apply})
    card = None
    if remaining > 0:
        card = _saved_card(jwt, participant_id)
        if not card:
            transaction_log["error"] = "No usable saved card found for checkout"
            print(f"  {transaction_log['error']}")
            return False
        payments.append({"paymentMethodType": "card-online", "amountCents": remaining,
                         "paymentMethodId": card["id"]})
    if not payments:
        payments.append({"paymentMethodType": "free", "amountCents": 0})

    payment_url = f"https://api.rec.us/v1/orders/{order_id}/pay"
    payment_data: dict = {"payments": payments}
    version = _checkout_version(od)
    if version is not None:
        payment_data["version"] = version
        payment_data["auditAffectedOrderItemIds"] = [i["id"] for i in od.get("items") or [] if i.get("id")]
    payment_body = {"data": payment_data}
    s2, result = _rec_api(
        payment_url,
        method="POST",
        body=payment_body,
        jwt=jwt,
    )
    transaction_log["payment"] = {
        "request": {
            "method": "POST",
            "url": payment_url,
            "body": payment_body,
        },
        "response": {"status": s2, "body": result},
    }
    if s2 == 200:
        # If payment is pending, confirm the Stripe PaymentIntent immediately —
        # rec.us cancels it within ~5 s if it isn't confirmed client-side.
        data_obj = result.get("data") or {}
        payment_status = str(data_obj.get("status") or "").lower()
        included_obj = result.get("included") or {}
        stripe_payments = (included_obj.get("payments") or [])
        stripe_confirmed = False
        if payment_status == "pending" and card:
            gd = next((p["gatewayData"] for p in stripe_payments
                       if (p.get("gatewayData") or {}).get("paymentIntentId")), {})
            pi_id  = gd.get("paymentIntentId")
            cs     = gd.get("clientSecret")
            pm_id_stripe = card["referenceId"]
            if pi_id and cs and STRIPE_PUBLISHABLE_KEY:
                print(f"  Confirming Stripe PI {pi_id[:28]}…")
                s_stripe, stripe_body = _stripe_confirm_payment_intent(pi_id, cs, pm_id_stripe)
                print(f"  Stripe confirm [{s_stripe}]: status={stripe_body.get('status')}")
                transaction_log["stripe_confirm"] = {"status": s_stripe, "body": stripe_body}
                stripe_confirmed = s_stripe == 200 and stripe_body.get("status") == "succeeded"

        payment_confirmed = payment_status in {"paid", "succeeded", "settled", "complete", "completed"} or stripe_confirmed
        transaction_log["verification"] = {
            "expected": {"date": date_str, "time": time_text, "court": court},
            "confirmed": payment_confirmed,
            "source": "payment",
            "payment_status": payment_status,
            "stripe_confirmed": stripe_confirmed,
            "attempts": [],
        }
        if payment_status == "pending" and credit_to_apply > 0 and credit_to_apply == total and remaining == 0:
            booking_id = _order_booking_id(od, date_str, time_str, court)
            if booking_id and _reconcile_pending_credit_booking(jwt, booking_id, transaction_log):
                payment_confirmed = True
                transaction_log["verification"].update({
                    "confirmed": True,
                    "source": "booking",
                    "booking_id": booking_id,
                })
                print(f"  Pending credit payment reconciled to confirmed booking {booking_id[:8]}.")
        transaction_log["identifiers"] = _booking_payment_identifiers(transaction_log)
        if payment_confirmed:
            print(f"  Payment confirmed! Treating Court {court} {date_str} {time_text} as booked.")
            return True

        print(f"  Payment returned 200 but was not confirmed: {json.dumps(result)[:200]}")
        return False

    print(f"  Payment failed [{s2}]: {json.dumps(result)[:200]}")
    return False
