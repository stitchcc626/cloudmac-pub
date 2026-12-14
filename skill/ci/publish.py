#!/usr/bin/env python3
"""把 work/*.ipa 通过 GitHub Contents API 写入指定仓库，便于直链下载。

env: IPA_PATH / OUT_REPO / OUT_BRANCH(默认 main) / GH_PAT
"""
import base64
import json
import os
import sys
import urllib.request

ipa = os.environ.get("IPA_PATH", "")
repo = os.environ.get("OUT_REPO", "")
branch = os.environ.get("OUT_BRANCH", "main") or "main"
token = os.environ.get("GH_PAT", "")
self_repo = os.environ.get("GITHUB_REPOSITORY", "")
# 发布到当前仓库时，内置 token 就够了，不必额外配 secret
if not token and repo and repo.lower() == self_repo.lower():
    token = os.environ.get("GH_TOKEN", "")

if not ipa or not repo or not token:
    print("skip: 缺少 IPA_PATH / OUT_REPO / GH_PAT（跨仓库发布才需要 CLOUDMAC_PAT）")
    sys.exit(0)

name = os.path.basename(ipa)
if "selfcheck" in name:
    print("skip: selfcheck 产物不发布")
    sys.exit(0)
with open(ipa, "rb") as f:
    raw = f.read()
if len(raw) < 1024:
    print("skip: ipa 太小")
    sys.exit(0)
print(f"publish {name} {len(raw)} bytes -> {repo}@{branch}")

api = f"https://api.github.com/repos/{repo}/contents/dist/{name}"
hdr = {
    "Authorization": f"token {token}",
    "Accept": "application/vnd.github+json",
    "User-Agent": "cloudmac",
}


def req(url, data=None, method="GET"):
    r = urllib.request.Request(url, data=data, headers=hdr, method=method)
    with urllib.request.urlopen(r, timeout=120) as resp:
        return json.loads(resp.read().decode() or "{}")


sha = ""
try:
    sha = req(f"{api}?ref={branch}").get("sha", "")
except Exception as e:  # 不存在
    print("no existing file:", e)

body = {
    "message": f"ci: publish {name}",
    "content": base64.b64encode(raw).decode(),
    "branch": branch,
}
if sha:
    body["sha"] = sha
out = req(api, data=json.dumps(body).encode(), method="PUT")
print("ok:", out.get("content", {}).get("download_url", "?"))
