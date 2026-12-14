#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloudmac.py — 借 GitHub Actions 的免费 macOS runner 编译 / 改签 iOS IPA

用法速查:
  cloudmac.py init                    # 建仓 + 上传工作流（私有库，默认）
  cloudmac.py patch app.ipa --bundle-id com.me.app --name 我的App --sign adhoc
  cloudmac.py build https://github.com/u/repo --scheme MyApp
  cloudmac.py status / logs / get

鉴权: 环境变量 GITHUB_TOKEN（或 GH_TOKEN），否则读 ~/.config/cloudmac/token
配置: ~/.config/cloudmac/config.json  {"owner": "...", "repo": "cloudmac"}
"""
import argparse
import base64
import http.client
import json
import os
import random
import shutil
import subprocess
import sys
import time
import urllib.error

try:  # 手机 DNS 会间歇性 EAI_AGAIN，装了兜底解析就用上
    import dnsx

    dnsx.install()
except Exception:
    pass
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"
CONF_DIR = Path.home() / ".config" / "cloudmac"
CONF_FILE = CONF_DIR / "config.json"
SKILL_DIR = Path(__file__).resolve().parent          # .../scripts
CI_DIR = SKILL_DIR / "ci"                            # 工作流与脚本模板
WF_NAME = "cloudmac.yml"
WORK_DIR = Path("/var/minis/workspace")
ATTACH_DIR = Path("/var/minis/attachments")


# ---------------------------------------------------------------- 基础工具
def die(msg, code=1):
    print(f"错误: {msg}", file=sys.stderr)
    sys.exit(code)


class _StripAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """GitHub 的 artifact/release 下载会 302 到 blob 存储，那里带 token 会 401。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and "api.github.com" not in urllib.parse.urlsplit(newurl).netloc:
            new.remove_header("Authorization")
            new.unredirected_hdrs.pop("Authorization", None)
        return new


urllib.request.install_opener(urllib.request.build_opener(_StripAuthOnRedirect()))


def hsize(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.0f} {u}" if u in ("B", "KB") else f"{n:.1f} {u}"
        n /= 1024


def info(msg):
    print(msg, flush=True)


def token():
    t = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if t:
        return t.strip()
    f = CONF_DIR / "token"
    if f.exists():
        return f.read_text().strip()
    die("没有找到 GitHub 令牌。请设置环境变量 GITHUB_TOKEN，"
        "或写入 " + str(f) + "（内容为 ghp_ 开头的 token）")


def load_conf():
    if CONF_FILE.exists():
        try:
            return json.loads(CONF_FILE.read_text())
        except Exception:
            pass
    return {}


def save_conf(c):
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    CONF_FILE.write_text(json.dumps(c, indent=2))


def api(method, path, data=None, raw_bytes=None, content_type=None, timeout=90):
    """调用 api.github.com，返回解析后的 JSON（或原始 bytes）。"""
    url = path if path.startswith("http") else API + path
    body = None
    headers = {
        "Authorization": "Bearer " + token(),
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "cloudmac-skill",
    }
    if raw_bytes is not None:
        body = raw_bytes
        headers["Content-Type"] = content_type or "application/octet-stream"
    elif data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    # 手机网络会抖：连接被重置 / 超时 / 5xx 一律退避重试
    last = ""
    for attempt in range(5):
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                blob = r.read()
                if not blob:
                    return None
                try:
                    return json.loads(blob)
                except Exception:
                    return blob
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:600]
            if e.code == 404:
                return None
            if e.code in (502, 503, 504) or e.code == 429:
                last = f"HTTP {e.code}"
                time.sleep(2 + attempt * 3)
                continue
            die(f"GitHub API {method} {path} -> HTTP {e.code}\n{detail}")
        except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
            last = getattr(e, "reason", None) or f"{type(e).__name__}: {e}"
            time.sleep(2 + attempt * 3)
            continue
    die(f"网络不稳定，重试 5 次仍失败（{method} {path}）: {last}")


def curl(args):
    r = subprocess.run(["curl", "-sS", "--fail", "--retry", "2", *args],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return r.returncode, r.stderr
    return 0, r.stdout


# ---------------------------------------------------------------- 账号 / 仓库
def whoami():
    u = api("GET", "/user")
    return u["login"]


def repo_full(args, need=True):
    conf = load_conf()
    owner = getattr(args, "owner", None) or conf.get("owner") or whoami()
    repo = getattr(args, "repo", None) or conf.get("repo") or "cloudmac"
    if need:
        r = api("GET", f"/repos/{owner}/{repo}")
        if r is None:
            die(f"仓库 {owner}/{repo} 不存在，先运行: cloudmac.py init")
    return owner, repo


def put_file(owner, repo, path, content_bytes, message, tries=3):
    enc = base64.b64encode(content_bytes).decode()
    url = f"/repos/{owner}/{repo}/contents/{urllib.parse.quote(path)}"
    for i in range(tries):
        cur = api("GET", url)
        payload = {"message": message, "content": enc}
        if cur and cur.get("sha"):
            payload["sha"] = cur["sha"]
        r = api("PUT", url, data=payload)
        if r:
            return r
        time.sleep(1.5)
    die(f"写入 {path} 失败")


SKILL_ROOT = SKILL_DIR.parent
SKILL_FILES = [
    ("skill/SKILL.md", "../SKILL.md"),
    ("skill/cloudmac.py", "cloudmac.py"),
    ("skill/dnsx.py", "dnsx.py"),
]


def skill_backup_files():
    """技能本体（文档 + CLI + CI 模板）的本地→仓库路径映射。"""
    out = []
    for repo_path, local in SKILL_FILES:
        out.append((repo_path, (SKILL_DIR / local).resolve()))
    for p in sorted(list(CI_DIR.glob("*.sh")) + list(CI_DIR.glob("*.py"))):
        out.append((f"skill/ci/{p.name}", p))
    out.append((f"skill/ci/{WF_NAME}", CI_DIR / WF_NAME))
    return out


def cmd_backup(args):
    owner, repo = repo_full(args)
    files = skill_backup_files()
    info(f"备份技能本体 → {owner}/{repo}")
    for repo_path, local in files:
        if not local.exists():
            info(f"  跳过（本地缺失）: {local.name}")
            continue
        put_file(owner, repo, repo_path, local.read_bytes(), f"skill: sync {repo_path}")
        info(f"  ↑ {repo_path}  ({hsize(local.stat().st_size)})")
    put_file(owner, repo, "skill/RESTORE.md",
             ("# 恢复技能\n\n"
              "重装/清空后在本机执行：\n\n"
              "```bash\n"
              f"curl -L https://api.github.com/repos/{owner}/{repo}/contents/skill/cloudmac.py "
              "| python3 -c \"import sys,json,base64;print(base64.b64decode(json.load(sys.stdin)['content']).decode())\" > cloudmac.py\n"
              "```\n\n或直接：`python3 cloudmac.py restore`（需已有 cloudmac.py 本体）。\n").encode(),
             "skill: restore note")
    info("备份完成")


def cmd_restore(args):
    owner, repo = repo_full(args)
    info(f"从 {owner}/{repo} 还原技能 → {SKILL_DIR.parent}")
    n = 0
    for repo_path, local in skill_backup_files():
        r = api("GET", f"/repos/{owner}/{repo}/contents/{urllib.parse.quote(repo_path)}")
        if not r or "content" not in r:
            info(f"  跳过（仓库无此文件）: {repo_path}")
            continue
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(base64.b64decode(r["content"]))
        info(f"  ↓ {repo_path}  ({hsize(len(base64.b64decode(r['content'])))})")
        n += 1
    try:
        os.chmod(SKILL_DIR / "cloudmac.py", 0o755)
    except OSError:
        pass
    info(f"还原 {n} 个文件")


def cmd_init(args):
    me = whoami()
    owner = args.owner or me
    repo = args.repo or "cloudmac"
    private = bool(getattr(args, "private", False)) and not args.public
    info(f"账号: {me}")

    r = api("GET", f"/repos/{owner}/{repo}")
    if r is None:
        info(f"创建仓库 {owner}/{repo}（{'私有' if private else '公开'}）…")
        r = api("POST", "/user/repos" if owner == me else f"/orgs/{owner}/repos", data={
            "name": repo,
            "private": private,
            "auto_init": True,
            "description": "cloudmac: 用 GitHub Actions 免费 macOS runner 编译/改签 iOS IPA",
        })
        if r is None:
            die("创建仓库失败（可能是同名仓库已存在或权限不足）")
        time.sleep(2)
    else:
        info(f"仓库已存在: {r['html_url']}（private={r['private']}）")

    save_conf({**load_conf(), "owner": owner, "repo": repo})
    push_templates(owner, repo)
    info(f"\n完成 → https://github.com/{owner}/{repo}/actions")
    info("提示: 公开仓库的 macOS 分钟数不限量；私有仓库在免费计划下每月约 200 分钟 macOS。")


def push_templates(owner, repo):
    files = [(f".github/workflows/{WF_NAME}", CI_DIR / WF_NAME)]
    for p in sorted(list(CI_DIR.glob("*.sh")) + list(CI_DIR.glob("*.py"))):
        files.append((f"ci/{p.name}", p))
    for path, local in files:
        data = local.read_bytes()
        put_file(owner, repo, path, data, f"cloudmac: update {path}")
        info(f"  ↑ {path}  ({len(data)} B)")
    # 让 shell 脚本在 runner 上可执行（Windows 检出会有 CRLF 问题，这里只清理 BOM/CRLF）
    info("模板已同步")


def cmd_push(args):
    owner, repo = repo_full(args)
    push_templates(owner, repo)
    info("ok")


# ---------------------------------------------------------------- release 资产
def get_release(owner, repo, tag):
    return api("GET", f"/repos/{owner}/{repo}/releases/tags/{urllib.parse.quote(tag)}")


def ensure_release(owner, repo, tag, name=None):
    r = get_release(owner, repo, tag)
    if r:
        return r
    r = api("POST", f"/repos/{owner}/{repo}/releases", data={
        "tag_name": tag,
        "name": name or tag,
        "body": "cloudmac 传输用 release（非正式发布）",
        "draft": False,
        "prerelease": True,
    })
    if r is None:
        die(f"创建 release {tag} 失败")
    return r


def upload_asset(owner, repo, tag, path, name=None):
    rel = ensure_release(owner, repo, tag)
    name = name or Path(path).name
    # 同名资产先删
    for a in rel.get("assets", []):
        if a["name"] == name:
            api("DELETE", f"/repos/{owner}/{repo}/releases/assets/{a['id']}")
    url = f"{UPLOADS}/repos/{owner}/{repo}/releases/{rel['id']}/assets?name={urllib.parse.quote(name)}"
    code, out = curl(["-X", "POST", "-H", "Authorization: Bearer " + token(),
                      "-H", "Content-Type: application/octet-stream",
                      "--data-binary", "@" + str(path), url])
    if code != 0:
        die(f"上传资产失败: {out[:300]}")
    try:
        j = json.loads(out)
        info(f"  ↑ {name}  {hsize(j.get('size', 0))}  ({j.get('state')})")
        return j
    except Exception:
        info(out[:300])
        return None


def cmd_upload(args):
    owner, repo = repo_full(args)
    upload_asset(owner, repo, args.tag, args.file, args.name)


def cmd_certs(args):
    owner, repo = repo_full(args)
    rr = api("GET", f"/repos/{owner}/{repo}")
    if rr and not rr.get("private"):
        die("证书不能传到公开仓库。请用私有仓库，或改用 --sign adhoc。")
    import zipfile
    tmp = WORK_DIR / "cloudmac-cert-bundle.zip"
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(args.p12, "cert.p12")
        z.write(args.profile, "profile.mobileprovision")
        z.writestr("pass.txt", args.password)
    info(f"证书包: {tmp} ({tmp.stat().st_size/1024:.0f} KB)")
    upload_asset(owner, repo, args.tag, tmp, "cert-bundle.zip")
    tmp.unlink()
    info(f"完成。之后加 --sign cert --cert-tag {args.tag} 即可用它签名。")

# ---------------------------------------------------------------- 触发与轮询
def latest_run_id(owner, repo):
    r = api("GET", f"/repos/{owner}/{repo}/actions/runs?event=workflow_dispatch&per_page=1")
    if not r or not r.get("workflow_runs"):
        return 0
    return r["workflow_runs"][0]["id"]


def set_var(owner, repo, name, value):
    base = f"/repos/{owner}/{repo}/actions/variables"
    cur = api("GET", base) or {}
    names = {v["name"] for v in cur.get("variables", [])}
    if value:
        if name in names:
            api("PATCH", f"{base}/{name}", data={"name": name, "value": value})
        else:
            api("POST", base, data={"name": name, "value": value})
    elif name in names:
        api("DELETE", f"{base}/{name}")


def set_out_repo(owner, repo, value):
    """发布目标仓库写在 Actions 变量 OUT_REPO 里；为空则清掉，避免误发布会话产物。"""
    base = f"/repos/{owner}/{repo}/actions/variables"
    cur = api("GET", base) or {}
    names = {v["name"]: v for v in cur.get("variables", [])}
    if value:
        if "OUT_REPO" in names:
            api("PATCH", f"{base}/OUT_REPO", data={"name": "OUT_REPO", "value": value})
        else:
            api("POST", base, data={"name": "OUT_REPO", "value": value})
        info(f"发布目标: {value}")
    elif "OUT_REPO" in names:
        api("DELETE", f"{base}/OUT_REPO")
        info("发布目标: 已关闭（不发布）")


def dispatch(owner, repo, inputs):
    pub = inputs.pop("_publish", "") if isinstance(inputs, dict) else ""
    runner = inputs.pop("_runner", "") if isinstance(inputs, dict) else ""
    set_out_repo(owner, repo, pub)
    if runner is not None:
        set_var(owner, repo, "RUNNER_LABEL", runner)
        if runner:
            info(f"runner: {runner}")
    wf = WF_NAME
    r = api("POST", f"/repos/{owner}/{repo}/actions/workflows/{wf}/dispatches",
            data={"ref": "main", "inputs": {k: str(v) for k, v in inputs.items() if v not in (None, "")}})
    if r is None:
        # 204 No Content 也会返回 None，检查最近 run 是否变化由调用方判断
        info("已提交工作流")
    return r


def wait_run(owner, repo, prev_id, timeout_min=45):
    t0 = time.time()
    rid = None
    while time.time() - t0 < timeout_min * 60:
        cur = latest_run_id(owner, repo)
        if cur and cur != prev_id:
            rid = cur
            break
        time.sleep(4)
    if not rid:
        die("超时：没有等到新的工作流运行")

    info(f"运行 id={rid}  https://github.com/{owner}/{repo}/actions/runs/{rid}")
    last = None
    misses = 0
    while time.time() - t0 < timeout_min * 60:
        try:
            r = api("GET", f"/repos/{owner}/{repo}/actions/runs/{rid}")
        except SystemExit:  # api() 重试耗尽时是 die()，这里不能直接放弃
            misses += 1
            if misses > 12:
                die("网络一直不通，先记下 run id，恢复后 get <id> 取产物")
            info(f"  网络抖动，稍后重试（{misses}）")
            time.sleep(10)
            continue
        misses = 0
        st, cv = r["status"], r["conclusion"]
        if st != last:
            info(f"  状态: {st}" + (f" / {cv}" if cv else ""))
            last = st
        if st == "completed":
            return rid, cv
        time.sleep(8)
    die("超时：工作流没有跑完")


def print_jobs(owner, repo, rid):
    r = api("GET", f"/repos/{owner}/{repo}/actions/runs/{rid}/jobs")
    for j in (r or {}).get("jobs", []):
        info(f"  job: {j['name']} -> {j['status']}/{j['conclusion']}")
        for s in j.get("steps", []):
            mark = "✓" if s["conclusion"] == "success" else ("✗" if s["conclusion"] in ("failure", "cancelled") else "·")
            info(f"    {mark} {s['name']}  [{s['conclusion'] or s['status']}]")


def http_get_file(url, dest, token_ok=True):
    """用 Python 下载（走 dnsx 兜底解析），替代 curl 以规避手机 DNS 抖动。"""
    last = ""
    for attempt in range(4):
        req = urllib.request.Request(url)
        if token_ok:
            req.add_header("Authorization", "Bearer " + token())
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("User-Agent", "cloudmac")
        try:
            with urllib.request.urlopen(req, timeout=180) as r, open(dest, "wb") as f:
                shutil.copyfileobj(r, f)
            return True, ""
        except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
            last = f"{type(e).__name__}: {e}"
            time.sleep(2 + attempt * 3)
    return False, last


def fetch_logs(owner, repo, rid, save=None):
    """下载运行日志 zip 并解出文本。日志接口 302 到 object storage，用 curl 处理跳转。"""
    dest = Path(save) if save else WORK_DIR / f"cloudmac-log-{rid}.zip"
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    url = f"{API}/repos/{owner}/{repo}/actions/runs/{rid}/logs"
    ok, err = http_get_file(url, dest)
    code, out = (0, "") if ok else (1, err)
    if code != 0:
        return None, f"日志下载失败（运行结束 90 天后会过期）: {out[:200]}"
    return dest, None


def read_logs_text(zip_path):
    import zipfile
    txt = []
    try:
        with zipfile.ZipFile(zip_path) as z:
            for n in z.namelist():
                if n.endswith(".txt"):
                    txt.append(f"=== {n} ===")
                    txt.append(z.read(n).decode("utf-8", "replace"))
    except Exception as e:
        return f"(无法解压日志: {e})"
    return "\n".join(txt)


def download_artifact(owner, repo, rid, outdir):
    r = api("GET", f"/repos/{owner}/{repo}/actions/runs/{rid}/artifacts")
    arts = (r or {}).get("artifacts", [])
    if not arts:
        return []
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    got = []
    for a in arts:
        zpath = outdir / (a["name"] + ".zip")
        ok, err = http_get_file(a["archive_download_url"], zpath)
        code, out = (0, "") if ok else (1, err)
        if code != 0:
            info(f"  ! 下载 {a['name']} 失败: {out[:150]}")
            continue
        info(f"  ↓ {a['name']}  {hsize(zpath.stat().st_size)}")
        import zipfile
        try:
            with zipfile.ZipFile(zpath) as z:
                z.extractall(outdir)
            zpath.unlink()
        except Exception as e:
            info(f"  ! 解压失败: {e}")
        got.append(outdir)
    return got


# ---------------------------------------------------------------- 高层命令
def new_tag(prefix):
    return f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}"


def common_inputs(args):
    """工作流只有 10 个 input 名额，因此把若干参数打包成组合字段。"""
    dylib = ""
    if getattr(args, "dylib_asset", ""):
        dylib = f"{args.payload_tag}::{args.dylib_asset}"
    proj = getattr(args, "project", "") or ""
    scheme = getattr(args, "scheme", "") or ""
    target = f"{proj}::{scheme}" if proj else (f"::{scheme}" if scheme else "")
    ver = getattr(args, "version", "") or ""
    if getattr(args, "build_number", ""):
        ver = f"{ver}+{args.build_number}" if ver else f"+{args.build_number}"
    repo_src = ""
    if getattr(args, "repo_url", ""):
        repo_src = args.repo_url
        if getattr(args, "repo_ref", ""):
            repo_src += "@" + args.repo_ref
    return {
        "mode": args.mode,
        "payload_tag": getattr(args, "payload_tag", "") or "",
        "repo_src": repo_src,
        "target": target,
        "bundle_id": getattr(args, "bundle_id", "") or "",
        "display_name": getattr(args, "display_name", "") or "",
        "version": ver,
        "sign": getattr(args, "sign", "") or "adhoc",
        "cert_tag": getattr(args, "cert_tag", "") or "",
        "dylib": dylib,
    }


def explain_block(owner, repo, rid):
    """没有日志时（job 未启动）从 check-runs annotation 读出真实原因。"""
    r = api("GET", f"/repos/{owner}/{repo}/actions/runs/{rid}/jobs")
    jobs = (r or {}).get("jobs", [])
    if jobs and not jobs[0].get("steps"):
        jid = jobs[0]["id"]
        ann = api("GET", f"/repos/{owner}/{repo}/check-runs/{jid}/annotations") or []
        msgs = [a.get("message", "") for a in ann]
        for m in msgs:
            info("  原因: " + m)
        joined = " ".join(msgs).lower()
        if "spending limit" in joined or "payments have failed" in joined:
            info(
                "\n  这是 GitHub 账户计费拦截，不是技能故障："
                f"\n  私有仓库的 macOS 分钟走付费额度。处理方式二选一："
                f"\n    1) 打开 https://github.com/settings/billing 设置 spending limit / 补支付方式，继续用私有仓库；"
                f"\n    2) 换成公开仓库跑（macOS 分钟免费不限量，但产物和源码公开）："
                f"\n       cloudmac.py init --repo cloudmac-pub --public"
            )
        elif "capacity" in joined or "not acquired" in joined:
            info("\n  GitHub 托管 macOS runner 暂时拿不到机器（平台容量问题，不是技能故障）：\n  过几分钟重跑同一条命令即可。")


def watch_and_fetch(owner, repo, prev, args):
    rid, concl = wait_run(owner, repo, prev)
    print_jobs(owner, repo, rid)
    if concl != "success":
        z, err = fetch_logs(owner, repo, rid)
        if z:
            txt = read_logs_text(z)
            lines = [l for l in txt.splitlines() if l.strip()]
            # 只留失败步骤附近的输出，别把整份日志糊到屏幕上
            hit = [i for i, l in enumerate(lines) if "##[error]" in l or "错误:" in l]
            tail = "\n".join(lines[max(0, (hit[0] if hit else len(lines)) - 12):][:45])
            info("\n--- 日志末尾 ---\n" + tail)
        else:
            info(err or "")
            explain_block(owner, repo, rid)
        die(f"构建失败（{concl}）")
    outdir = Path(args.out or (WORK_DIR / f"cloudmac-out-{rid}"))
    download_artifact(owner, repo, rid, outdir)
    ipas = sorted(outdir.rglob("*.ipa"))
    for ipa in ipas:
        info(f"\nIPA: {ipa}  ({hsize(ipa.stat().st_size)})")
        if not args.no_copy:
            try:
                ATTACH_DIR.mkdir(parents=True, exist_ok=True)
                dst = ATTACH_DIR / ipa.name
                try:
                    shutil.copy2(ipa, dst)
                except OSError:
                    with open(ipa, "rb") as f, open(dst, "wb") as g:
                        shutil.copyfileobj(f, g)
                info(f"已复制到 attachments: {dst}")
                info("minis://attachments/" + urllib.parse.quote(ipa.name))
            except Exception as e:
                info(f"(复制到 attachments 失败: {e}，直接用上面的路径)")
    return ipas


def do_patch(args):
    owner, repo = repo_full(args)
    if not Path(args.ipa).exists():
        die(f"找不到文件 {args.ipa}")
    tag = args.tag or new_tag("in")
    info(f"[1/4] 上传 {Path(args.ipa).name} → release {tag}")
    upload_asset(owner, repo, tag, args.ipa)
    if args.dylib:
        info(f"[1b ] 上传 dylib {Path(args.dylib).name} → release {tag}")
        upload_asset(owner, repo, tag, args.dylib)
        args.dylib_asset = Path(args.dylib).name
    args.mode = "patch"
    args.payload_tag = tag
    prev = latest_run_id(owner, repo)
    info("[2/4] 触发 macOS runner")
    dispatch(owner, repo, dict(common_inputs(args), _publish=args.publish))
    if args.no_watch:
        info("已触发，未等待。用 cloudmac.py status 查看。")
        return
    info("[3/4] 等待构建…")
    ipas = watch_and_fetch(owner, repo, prev, args)
    # 公开仓库里中转的原始 IPA 不能留着，跑完就删
    if not args.keep_payload:
        cleanup_payload(owner, repo, args.payload_tag)
    else:
        info(f"(保留中转 release {args.payload_tag}；用 rm --tag 手动清理)")


def do_build(args):
    owner, repo = repo_full(args)
    args.mode = "build"
    args.repo_url = args.repo_url
    args.repo_ref = args.ref or ""
    args.payload_tag = ""
    prev = latest_run_id(owner, repo)
    info("[1/3] 触发 macOS runner 编译 " + args.repo_url)
    dispatch(owner, repo, dict(common_inputs(args), _publish=args.publish))
    if args.no_watch:
        info("已触发，未等待。")
        return
    info("[2/3] 等待 xcodebuild…")
    watch_and_fetch(owner, repo, prev, args)


def do_run(args):
    owner, repo = repo_full(args)
    inputs = common_inputs(args)
    for kv in args.input or []:
        k, _, v = kv.partition("=")
        inputs[k] = v
    prev = latest_run_id(owner, repo)
    inputs["_publish"] = getattr(args, "publish", "")
    inputs["_runner"] = getattr(args, "runner", None)
    dispatch(owner, repo, inputs)
    info("已触发: " + json.dumps({k: v for k, v in inputs.items() if v}, ensure_ascii=False))
    if args.no_watch:
        return
    watch_and_fetch(owner, repo, prev, args)


def cmd_status(args):
    owner, repo = repo_full(args)
    if args.run_id:
        r = api("GET", f"/repos/{owner}/{repo}/actions/runs/{args.run_id}")
        info(f"{r['status']}/{r['conclusion']}  {r['html_url']}")
        print_jobs(owner, repo, args.run_id)
        return
    r = api("GET", f"/repos/{owner}/{repo}/actions/runs?per_page={args.limit}")
    for w in (r or {}).get("workflow_runs", []):
        info(f"{w['id']}  {w['status']:<12} {str(w['conclusion']):<10} {w['created_at']}  {w['name']}")


def cmd_logs(args):
    owner, repo = repo_full(args)
    rid = args.run_id
    if not rid:
        r = api("GET", f"/repos/{owner}/{repo}/actions/runs?per_page=1")
        rid = r["workflow_runs"][0]["id"]
    z, err = fetch_logs(owner, repo, rid, args.save)
    if not z:
        die(err)
    txt = read_logs_text(z)
    lines = txt.splitlines()
    n = args.lines or 200
    info("\n".join(lines[-n:]))
    info(f"\n(完整日志: {z})")


def cmd_get(args):
    owner, repo = repo_full(args)
    rid = args.run_id
    if not rid:
        r = api("GET", f"/repos/{owner}/{repo}/actions/runs?per_page=1")
        rid = r["workflow_runs"][0]["id"]
    outdir = Path(args.out or (WORK_DIR / f"cloudmac-out-{rid}"))
    download_artifact(owner, repo, rid, outdir)
    for ipa in sorted(outdir.rglob("*.ipa")):
        info(f"IPA: {ipa}")


def cleanup_payload(owner, repo, tag):
    if not tag:
        return
    rel = get_release(owner, repo, tag)
    if not rel:
        return
    api("DELETE", f"/repos/{owner}/{repo}/releases/{rel['id']}")
    info(f"已清理中转 release: {tag}")


def cmd_rm(args):
    owner, repo = repo_full(args)
    rel = get_release(owner, repo, args.tag)
    if not rel:
        info("没有这个 release")
        return
    api("DELETE", f"/repos/{owner}/{repo}/releases/{rel['id']}")
    info(f"已删除 release {args.tag}")


def cmd_whoami(args):
    u = api("GET", "/user")
    conf = load_conf()
    nm = f"  ({u['name']})" if u.get("name") else ""
    info(f"登录: {u['login']}{nm}")
    info(f"默认仓库: {conf.get('owner', u['login'])}/{conf.get('repo', '(未配置)')}")
    if args.repos:
        for r in api("GET", "/user/repos?per_page=100&sort=updated") or []:
            info(f"  {r['full_name']:<40} {'private' if r['private'] else 'public'}")

# ---------------------------------------------------------------- 参数解析
def build_parser():
    p = argparse.ArgumentParser(
        prog="cloudmac", description="用 GitHub Actions 免费 macOS runner 编译/改签 iOS IPA")
    p.add_argument("--owner", help="仓库所有者（默认账号本身）")
    p.add_argument("--repo", help="仓库名（默认 cloudmac，见 config.json）")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_common(sp, watch=True):
        sp.add_argument("--sign", default="adhoc", choices=["adhoc", "none", "cert"],
                        help="adhoc=本机自签(越狱/TrollStore)  cert=用证书签(需先 certs 上传)")
        sp.add_argument("--cert-tag", default="", help="证书包所在 release tag")
        sp.add_argument("--bundle-id", default="", help="改包名，如 com.me.app")
        sp.add_argument("--display-name", default="", help="改显示名/桌面名字")
        sp.add_argument("--version", default="", help="CFBundleShortVersionString")
        sp.add_argument("--build-number", default="", help="CFBundleVersion")
        sp.add_argument("--dylib", default="", help="要注入的 .dylib（TrollFools/插件）")
        sp.add_argument("--tag", default="", help="输入资产用的 release tag")
        sp.add_argument("--out", default="", help="产物输出目录")
        sp.add_argument("--no-copy", action="store_true", help="不复制 IPA 到 attachments")
        sp.add_argument("--publish", default="", help="发布到 owner/repo 的 dist/ 拿直链（留空不发布）")
        sp.add_argument("--runner", default=None, help="换 runner 池：macos-15 / macos-14 / macos-13")
        sp.add_argument("--watch", dest="no_watch", action="store_false", help="等待并取回产物")
        sp.add_argument("--no-watch", dest="no_watch", action="store_true", help="只触发不等待")

    sp = sub.add_parser("init", help="创建仓库并上传工作流")
    sp.add_argument("--repo", dest="repo", help="仓库名")
    sp.add_argument("--public", action="store_true", help="(默认就是公开) 建公开仓库")
    sp.add_argument("--private", action="store_true", help="建私有仓库（额度耗尽后跑不起来）")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("push", help="只同步工作流/脚本模板")
    sp.set_defaults(func=cmd_push)

    sp = sub.add_parser("whoami", help="查看当前账号与仓库")
    sp.add_argument("--repos", action="store_true", help="列出仓库")
    sp.set_defaults(func=cmd_whoami)

    sp = sub.add_parser("patch", help="改包：改 bundle id / 名字 / 版本 / 注 dylib / 重签")
    sp.add_argument("ipa", help="输入 .ipa 路径")
    add_common(sp)
    sp.add_argument("--keep-payload", action="store_true")
    sp.set_defaults(func=do_patch)

    sp = sub.add_parser("build", help="从源码编译：git 仓库 → 未签名 IPA")
    sp.add_argument("repo_url", help="源码 git 地址")
    sp.add_argument("--ref", default="", help="分支/标签")
    sp.add_argument("--project", default="", help=".xcodeproj / .xcworkspace 路径")
    sp.add_argument("--scheme", default="", help="scheme（留空自动取第一个）")
    add_common(sp)
    sp.set_defaults(func=do_build)

    sp = sub.add_parser("run", help="原始触发（--input k=v 传任意参数）")
    sp.add_argument("--mode", default="patch", choices=["patch", "build", "selfcheck"])
    sp.add_argument("--payload-tag", default="")
    sp.add_argument("--input", action="append", help="额外输入 k=v，可多次")
    add_common(sp)
    sp.set_defaults(func=do_run)

    sp = sub.add_parser("upload", help="把文件传到 release（patch 的输入）")
    sp.add_argument("file")
    sp.add_argument("--tag", required=True)
    sp.add_argument("--name", default="")
    sp.set_defaults(func=cmd_upload)

    sp = sub.add_parser("certs", help="上传签名证书包（仅私有仓库）")
    sp.add_argument("p12")
    sp.add_argument("profile", help="mobileprovision")
    sp.add_argument("--password", required=True, help="p12 密码")
    sp.add_argument("--tag", default="certs")
    sp.set_defaults(func=cmd_certs)

    sp = sub.add_parser("backup", help="把技能本体（文档+CLI+CI）备份到仓库")
    sp.set_defaults(func=cmd_backup)

    sp = sub.add_parser("restore", help="从仓库还原技能本体")
    sp.set_defaults(func=cmd_restore)

    sp = sub.add_parser("status", help="查看运行状态")
    sp.add_argument("run_id", nargs="?")
    sp.add_argument("--limit", type=int, default=5)
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("logs", help="看日志")
    sp.add_argument("run_id", nargs="?")
    sp.add_argument("--lines", type=int, default=200)
    sp.add_argument("--save", default="")
    sp.set_defaults(func=cmd_logs)

    sp = sub.add_parser("get", help="下载最近一次运行的产物")
    sp.add_argument("run_id", nargs="?")
    sp.add_argument("--out", default="")
    sp.set_defaults(func=cmd_get)

    sp = sub.add_parser("rm", help="删除传输用 release")
    sp.add_argument("tag")
    sp.set_defaults(func=cmd_rm)
    return p


def main():
    args = build_parser().parse_args()
    try:
        args.func(args)
    except KeyboardInterrupt:
        info("\n中断")


if __name__ == "__main__":
    main()
