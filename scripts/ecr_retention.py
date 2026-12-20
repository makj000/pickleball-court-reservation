"""Preview ECR retention without modifying AWS."""
import csv
import json
import os
import subprocess
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")
REPO = "pickleball-monitor"
ACCOUNT = "392202703753"
REGION = "us-west-2"
URI = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/{REPO}"


def aws(*args):
    command = ["aws", "--profile", os.getenv("AWS_PROFILE", "pickleball"),
               "--region", REGION, "--output", "json", *args]
    return json.loads(subprocess.check_output(command))


def inventory():
    if aws("sts", "get-caller-identity")["Account"] != ACCOUNT:
        raise ValueError("Unexpected AWS account")
    images = aws("ecr", "describe-images", "--repository-name", REPO)["imageDetails"]
    indexes = [i["imageDigest"] for i in images if i.get("imageManifestMediaType", "").endswith(
        ("image.index.v1+json", "manifest.list.v2+json"))]
    children = {}
    for start in range(0, len(indexes), 100):
        ids = ["imageDigest=" + d for d in indexes[start:start + 100]]
        result = aws("ecr", "batch-get-image", "--repository-name", REPO, "--image-ids", *ids)
        if result.get("failures") or len(result["images"]) != len(ids):
            raise ValueError("Incomplete ECR index lookup")
        for item in result["images"]:
            children[item["imageId"]["imageDigest"]] = [
                m["digest"] for m in json.loads(item["imageManifest"])["manifests"]]
    live = aws("lambda", "get-function", "--function-name", REPO,
               "--query", "Code.ResolvedImageUri")
    repo, digest = live.split("@")
    if repo != URI:
        raise ValueError("Unexpected Lambda repository")
    return images, children, digest


def quarter(t):
    local = t.astimezone(PT)
    return local.year * 4 + (local.month - 1) // 3


def plan(images, children, live, now):
    pushed = {i["imageDigest"]: datetime.fromisoformat(i["imagePushedAt"].replace("Z", "+00:00"))
              for i in images}
    members = {d for group in children.values() for d in group}
    if live not in pushed or not members.issubset(pushed):
        raise ValueError("Missing deployed image or index dependency")
    ordered = sorted(pushed, key=lambda d: (pushed[d], d), reverse=True)
    roots = [d for d in ordered if d not in members]
    keep = {d: "latest three" for d in roots[:3]}
    pending = set(range(quarter(now) - 3, quarter(now)))
    for d in roots:
        q = quarter(pushed[d])
        if q in pending:
            keep.setdefault(d, f"{q // 4} Q{q % 4 + 1}")
            pending.remove(q)
    keep[live] = "live Lambda"
    stack = list(keep)
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in keep:
                keep[child] = "retained index dependency"
                stack.append(child)
    return [(d, pushed[d].astimezone(PT).isoformat(), keep.get(d)) for d in ordered]


def main():
    if len(sys.argv) > 1 and sys.argv[1:] != [REGION, REPO, URI]:
        raise ValueError("Deployment target does not match retention repository")
    images, children, live = inventory()
    rows = plan(images, children, live, datetime.now(PT))
    kept = sum(reason is not None for _, _, reason in rows)
    print(f"\033[40;97mECR preview only | {kept} keep | {len(rows)-kept} candidates | 0 deleted\033[0m",
          file=sys.stderr)
    writer = csv.writer(sys.stdout)
    writer.writerow(["Decision", "Repository", "Digest", "Pushed PT", "Reason"])
    for digest, pushed, reason in rows:
        writer.writerow(["KEEP" if reason else "REVIEW", URI, digest, pushed,
                         reason or "outside retention window"])


if __name__ == "__main__":
    main()
