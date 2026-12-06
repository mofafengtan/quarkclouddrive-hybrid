#!/usr/bin/env python3
import argparse
import http.cookiejar
import json
import os
import random
import re
import shutil
import string
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from pathlib import Path

ACCOUNT_ORIGIN = "https://uop.quark.cn"
CLIENT_ID = "532"
QR_LIFETIME = 180
QR_PAGE = "https://su.quark.cn/4_eMHBJ"
CONFIG_URL = "https://drive-pc.quark.cn/1/clouddrive/config?pr=ucpro&fr=pc"
DOWNLOAD_URL = "https://drive-pc.quark.cn/1/clouddrive/file/download"
LIST_URL = "https://drive-pc.quark.cn/1/clouddrive/file/sort"
RAW_FID_RE = re.compile(r"^[0-9a-fA-F]{32}$")
DEFAULT_COOKIE_FILE = Path.home() / ".config/quark/cookie"
DEFAULT_STATUS_FILE = Path.home() / ".config/quark/web_session_status.json"
WEB_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 QuarkPC/6.0.8.649"
)
CLOUD_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) quark-cloud-drive/2.5.56 Chrome/100.0.4896.160 "
    "Electron/18.3.5.12-a038f7b798 Safari/537.36 Channel/pckk_other_ch"
)


class QuarkError(RuntimeError):
    pass


class SessionExpired(QuarkError):
    pass


def log(message):
    print(datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"), message, file=sys.stderr, flush=True)


def atomic_write_text(path, text, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        dir_fd = os.open(path.parent, getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def parse_cookie(header):
    values = {}
    for part in header.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        key, value = part.split("=", 1)
        if key:
            values[key] = value
    return values


def format_cookie(values):
    return "; ".join(f"{key}={value}" for key, value in values.items())


def load_cookie(path):
    path = Path(path)
    if not path.is_file():
        raise SessionExpired(f"未找到 Web 会话文件：{path}；请先执行 login")
    cookie = path.read_text().strip()
    if "__pus" not in parse_cookie(cookie):
        raise SessionExpired("Web 登录 Cookie 不完整；请重新执行 login")
    return cookie


def save_cookie(path, cookie):
    if "__pus" not in parse_cookie(cookie):
        raise QuarkError("登录响应缺少完整 Cookie，未保存")
    atomic_write_text(path, cookie + "\n")


def merge_set_cookies(cookie, set_cookies):
    values = parse_cookie(cookie)
    for header in set_cookies or []:
        parsed = SimpleCookie()
        try:
            parsed.load(header)
        except Exception:
            continue
        for key, morsel in parsed.items():
            values[key] = morsel.value
    return format_cookie(values)


def write_status(path, valid, reason=""):
    data = {
        "valid": bool(valid),
        "checked_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "reason": reason,
    }
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def read_status(path):
    path = Path(path)
    if not path.is_file():
        return {"valid": False, "checked_at": "", "reason": "尚未检查"}
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {"valid": False, "checked_at": "", "reason": "状态文件不可读"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Session:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar), NoRedirect()
        )

    def request(self, url, *, method="GET", ua=WEB_UA, origin="https://pan.quark.cn",
                referer="https://pan.quark.cn/", headers=None, body=None, timeout=30):
        request_headers = {
            "User-Agent": ua,
            "Origin": origin,
            "Referer": referer,
            "Accept": "application/json, text/plain, */*",
        }
        if headers:
            request_headers.update(headers)
        request = urllib.request.Request(url, data=body, method=method, headers=request_headers)
        try:
            with self.opener.open(request, timeout=timeout) as response:
                raw = response.read()
                set_cookies = response.headers.get_all("Set-Cookie") or []
                return raw, set_cookies
        except urllib.error.HTTPError as error:
            raise QuarkError(f"夸克接口返回 HTTP {error.code}") from None

    def get_json(self, url, **kwargs):
        raw, set_cookies = self.request(url, method="GET", **kwargs)
        try:
            return json.loads(raw.decode("utf-8", "replace")), set_cookies
        except json.JSONDecodeError:
            raise QuarkError("夸克接口返回了非 JSON 响应") from None

    def cookie_header(self, url):
        request = urllib.request.Request(url)
        return self.jar.add_cookie_header(request) or request.get_header("Cookie") or ""

    def merged_cookie(self, urls):
        merged = {}
        for url in urls:
            for key, value in parse_cookie(self.cookie_header(url)).items():
                merged[key] = value
        return format_cookie(merged)


def request_id():
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=16))


def qr_url(token):
    query = urllib.parse.urlencode({
        "token": token,
        "client_id": CLIENT_ID,
        "ssb": "weblogin",
        "uc_param_str": "",
        "uc_biz_str": "S:custom|OPT:SAREA@0|OPT:IMMERSIVE@1|OPT:BACK_BTN_STYLE@0",
    })
    return f"{QR_PAGE}?{query}"


def show_qr(url, png_path=None):
    if png_path:
        png_path = Path(png_path)
        png_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            subprocess.run(
                ["qrencode", "-o", str(png_path), "-s", "8", "-m", "2"],
                input=url.encode(), check=True,
            )
            os.chmod(png_path, 0o600)
            log(f"二维码图片：{png_path}")
        except (FileNotFoundError, subprocess.CalledProcessError):
            pass
    try:
        output = subprocess.run(
            ["qrencode", "-t", "ANSIUTF8", "-m", "2"],
            input=url.encode(), capture_output=True, check=True,
        ).stdout.decode()
        print(output)
        return True
    except (FileNotFoundError, subprocess.CalledProcessError):
        return False


def await_ticket(session, qr_png, round_no, max_rounds):
    log(f"第 {round_no}/{max_rounds} 个二维码：正在获取")
    data, _ = session.get_json(
        f"{ACCOUNT_ORIGIN}/cas/ajax/getTokenForQrcodeLogin"
        f"?client_id={CLIENT_ID}&v=1.2&request_id={request_id()}"
    )
    if data.get("status") != 2000000:
        raise QuarkError(f"获取二维码失败，状态码 {data.get('status')}")
    token = data["data"]["members"]["token"]
    url = qr_url(token)
    print()
    if not show_qr(url, qr_png):
        log("未安装 qrencode，请手动打开下面的链接扫码")
    print(f"\n扫码链接（{QR_LIFETIME} 秒内有效）：\n{url}\n")
    log("请用夸克 App 扫码并在手机上确认登录")

    deadline = time.time() + QR_LIFETIME
    while time.time() < deadline:
        time.sleep(3)
        data, _ = session.get_json(
            f"{ACCOUNT_ORIGIN}/cas/ajax/getServiceTicketByQrcodeToken"
            f"?client_id={CLIENT_ID}&v=1.2&request_id={request_id()}"
            f"&token={urllib.parse.quote(token)}"
        )
        status = data.get("status")
        if status == 50004001:
            continue
        if status == 50004002:
            log("二维码已过期，自动换一个新的")
            return None
        if status == 2000000:
            return data["data"]["members"]["service_ticket"]
        raise QuarkError(f"扫码失败，状态码 {status}")
    log("等待超时，自动换一个新的")
    return None


def login(cookie_file, status_file, qr_png=None, max_rounds=10):
    for round_no in range(1, max_rounds + 1):
        session = Session()
        ticket = await_ticket(session, qr_png, round_no, max_rounds)
        if ticket:
            break
    else:
        raise QuarkError(f"连续 {max_rounds} 个二维码都未扫码")

    log("扫码成功，正在换取网盘登录态")
    info, _ = session.get_json(
        "https://pan.quark.cn/account/info?" + urllib.parse.urlencode({"st": ticket})
    )
    if not info.get("success"):
        raise QuarkError("登录票据已失效，请重新执行 login")
    user = info.get("data") or {}
    config, _ = session.get_json(CONFIG_URL, ua=CLOUD_UA)
    if config.get("status") != 200 or config.get("code") != 0:
        raise QuarkError("网盘登录状态获取失败")
    cookie = session.merged_cookie([
        "https://pan.quark.cn/",
        CONFIG_URL,
    ])
    save_cookie(cookie_file, cookie)
    validate_cookie(cookie_file, status_file, cookie)
    log(f"登录账号：{user.get('nickname') or '未知'}")
    log(f"Web 会话已保存并验证：{cookie_file}")


def validate_cookie(cookie_file, status_file, cookie=None):
    original = cookie or load_cookie(cookie_file)
    renewal_values = parse_cookie(original)
    renewal_values.pop("__puus", None)
    renewal_cookie = format_cookie(renewal_values)
    session = Session()
    try:
        raw, set_cookies = session.request(
            CONFIG_URL,
            ua=CLOUD_UA,
            headers={
                "Cookie": renewal_cookie,
                "Content-Type": "application/json",
            },
        )
        result = json.loads(raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as error:
        write_status(status_file, False, f"http_{error.code}")
        raise SessionExpired(f"Web 会话已失效（HTTP {error.code}），请重新扫码") from None
    except QuarkError as error:
        write_status(status_file, False, str(error))
        raise SessionExpired(f"Web 会话校验失败：{error}") from None
    except json.JSONDecodeError:
        write_status(status_file, False, "invalid_json")
        raise SessionExpired("Web 会话校验返回异常，请重新扫码") from None

    if result.get("status") != 200 or result.get("code") != 0:
        reason = f"status_{result.get('status')}_code_{result.get('code')}"
        write_status(status_file, False, reason)
        raise SessionExpired("Web 会话已失效，请重新扫码")

    updated = merge_set_cookies(original, set_cookies)
    if "__puus" not in parse_cookie(updated):
        write_status(status_file, False, "missing_download_signature")
        raise SessionExpired("Web 会话未返回新的下载签名，请重新扫码")
    if updated != original:
        save_cookie(cookie_file, updated)
    write_status(status_file, True, "renewed")
    return updated


def web_list(cookie, parent_fid, page=1, page_size=100):
    params = {
        "pr": "ucpro",
        "fr": "pc",
        "uc_param_str": "",
        "pdir_fid": parent_fid,
        "_page": page,
        "_size": page_size,
        "_fetch_total": "false",
        "_fetch_sub_dirs": "0",
        "_sort": "updated_at",
        "__dt": random.randint(100, 9999),
        "__t": int(time.time() * 1000),
    }
    url = LIST_URL + "?" + urllib.parse.urlencode(params)
    session = Session()
    result, _ = session.get_json(
        url,
        ua=CLOUD_UA,
        headers={"Cookie": cookie},
        timeout=60,
    )
    if result.get("status") != 200 or result.get("code") != 0:
        raise QuarkError(f"读取网盘目录失败：{result.get('message') or result.get('code')}")
    data = result.get("data") or {}
    return data.get("list") or data.get("files") or []


def find_child_fid(cookie, parent_fid, name):
    seen = set()
    for page in range(1, 1000):
        files = web_list(cookie, parent_fid, page)
        added = 0
        for item in files:
            fid = item.get("fid")
            if fid and fid not in seen:
                seen.add(fid)
                added += 1
            if item.get("file_name") == name and fid:
                return fid, item
        if not files or added == 0:
            break
    raise QuarkError(f"网盘路径中找不到：{name}")


def normalize_path(path):
    if isinstance(path, (list, tuple)):
        parts = []
        for item in path:
            parts.extend(normalize_path(item))
        return parts
    if isinstance(path, dict):
        value = path.get("name") or path.get("file_name") or path.get("filename") or path.get("missing")
        return normalize_path(value) if value else []
    text = str(path or "").strip().replace("\\", "/")
    return [part for part in text.split("/") if part and part != "夸克网盘"]


def artifact_path_for_fid(fid):
    skill_root = Path(__file__).resolve().parent.parent
    directories = [
        skill_root / "qoder" / "search",
        skill_root / "qoder" / "browse",
        skill_root / "hermes" / "search",
        skill_root / "hermes" / "browse",
        Path.cwd() / "search",
        Path.cwd() / "browse",
    ]
    for directory in directories:
        if not directory.is_dir():
            continue
        for artifact in sorted(directory.rglob("*.jsonl"), reverse=True):
            try:
                lines = artifact.read_text().splitlines()
            except OSError:
                continue
            for line in lines:
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(item, dict) or item.get("fid") != fid:
                    continue
                parts = normalize_path(item.get("full_path"))
                filename = item.get("filename") or item.get("file_name")
                if filename and (not parts or parts[-1] != filename):
                    parts.append(filename)
                if parts:
                    return parts, artifact
    return None, None


def resolve_web_fid(cookie, fid, path=None):
    fid = str(fid).strip()
    if RAW_FID_RE.fullmatch(fid):
        return fid.lower()
    if path:
        parts = normalize_path(path)
    else:
        parts, artifact = artifact_path_for_fid(fid)
        if parts:
            log(f"已从搜索结果缓存解析路径：{artifact}")
    if not parts:
        raise QuarkError(
            "该 FID 是官方加密 ID，不能直接用于 Web 下载；"
            "请先执行官方 search，或为 download 增加 --path \"完整网盘路径/文件名\""
        )
    parent_fid = "0"
    for index, part in enumerate(parts):
        parent_fid, item = find_child_fid(cookie, parent_fid, part)
        if index < len(parts) - 1 and not item.get("dir"):
            raise QuarkError(f"网盘路径中的目录实际不是文件夹：{part}")
    return parent_fid


def get_download_info(cookie_file, status_file, fid):
    cookie = load_cookie(cookie_file)
    if "__puus" not in parse_cookie(cookie):
        raise SessionExpired("下载签名缺失，请先执行 check 或 keepalive")
    params = {
        "pr": "ucpro",
        "fr": "pc",
        "sys": "win32",
        "ve": "2.5.56",
        "ut": "",
        "guid": "",
    }
    url = DOWNLOAD_URL + "?" + urllib.parse.urlencode(params)
    body = json.dumps({"fids": [fid]}).encode()
    session = Session()
    try:
        raw, set_cookies = session.request(
            url,
            method="POST",
            ua=CLOUD_UA,
            headers={
                "Cookie": cookie,
                "Content-Type": "application/json",
                "Accept": "application/json, text/plain, */*",
                "accept-language": "zh-CN",
            },
            body=body,
            timeout=60,
        )
        result = json.loads(raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as error:
        write_status(status_file, False, f"download_http_{error.code}")
        raise SessionExpired(f"换取下载地址失败（HTTP {error.code}），请重新扫码") from None
    except json.JSONDecodeError:
        raise QuarkError("换取下载地址返回了非 JSON 响应") from None

    if result.get("code") != 0:
        write_status(status_file, False, f"download_code_{result.get('code')}")
        raise QuarkError(f"换取下载地址失败：{result.get('msg') or result.get('code')}")
    data = result.get("data") or []
    if not data:
        raise QuarkError("换取下载地址失败：响应中没有文件信息")
    item = data[0]
    download_url = item.get("download_url") or ""
    if not download_url:
        raise QuarkError("换取下载地址失败：没有下载地址")
    updated = merge_set_cookies(cookie, set_cookies)
    if updated != cookie:
        save_cookie(cookie_file, updated)
    write_status(status_file, True, "download")
    return {
        "url": download_url,
        "name": item.get("file_name") or fid,
        "size": int(item.get("size") or 0),
        "cookie": updated,
    }


def safe_filename(name):
    name = Path(name).name
    name = name.replace("\x00", "").strip()
    if not name or name in {".", ".."}:
        raise QuarkError("下载文件名无效")
    return name


def aria2_input_file(url, cookie=None):
    fd, path = tempfile.mkstemp(prefix="quark-download-", suffix=".txt")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(url + "\n")
            host = (urllib.parse.urlparse(url).hostname or "").lower()
            trusted = ("quark.cn", "uc.cn", "aliyuncs.com", "alibaba.com")
            if cookie and any(host == domain or host.endswith("." + domain) for domain in trusted):
                f.write(f"  header=Cookie: {cookie}\n")
        return path
    except Exception:
        os.unlink(path)
        raise


def download(cookie_file, status_file, fid, output_dir, output_name=None,
             connections=16, max_attempts=6, path=None):
    aria2c = shutil.which("aria2c")
    if not aria2c:
        raise QuarkError("未安装 aria2c，请先安装 aria2")
    if connections < 1 or connections > 16:
        raise QuarkError("connections 必须在 1 到 16 之间")
    if max_attempts < 1:
        raise QuarkError("max_attempts 必须大于 0")

    output_dir = Path(output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    validate_cookie(cookie_file, status_file)
    log("Web 会话已自动保活，无需扫码")
    cookie = load_cookie(cookie_file)
    fid = resolve_web_fid(cookie, fid, path)
    target = None
    expected_size = 0
    last_error = ""

    for attempt in range(1, max_attempts + 1):
        info = get_download_info(cookie_file, status_file, fid)
        if target is None:
            target = output_dir / safe_filename(output_name or info["name"])
            expected_size = info["size"]
        if expected_size and target.is_file() and target.stat().st_size == expected_size:
            log(f"文件已存在且大小一致：{target}")
            return target
        if target.is_file() and expected_size and target.stat().st_size > expected_size:
            raise QuarkError(f"现有文件大于预期大小，停止覆盖：{target}")

        input_path = aria2_input_file(info["url"], info.get("cookie"))
        command = [
            aria2c,
            f"--input-file={input_path}",
            f"--dir={output_dir}",
            f"--out={target.name}",
            "--continue=true",
            "--auto-file-renaming=false",
            "--allow-overwrite=true",
            "--file-allocation=none",
            f"--max-connection-per-server={connections}",
            f"--split={connections}",
            "--min-split-size=10M",
            "--max-tries=5",
            "--retry-wait=3",
            "--timeout=60",
            "--connect-timeout=20",
            "--summary-interval=15",
            "--console-log-level=warn",
            "--download-result=full",
            f"--user-agent={CLOUD_UA}",
        ]
        log(f"开始下载：{target.name}（第 {attempt}/{max_attempts} 次）")
        try:
            result = subprocess.run(command, check=False)
        finally:
            os.unlink(input_path)
        if result.returncode == 0:
            if not expected_size or target.stat().st_size == expected_size:
                log(f"下载完成：{target}")
                return target
            last_error = f"大小不一致：{target.stat().st_size}/{expected_size}"
        else:
            last_error = f"aria2c 退出码 {result.returncode}"
        if attempt < max_attempts:
            validate_cookie(cookie_file, status_file)
            log(f"本次下载未完成（{last_error}），刷新地址后续传")
            time.sleep(5)
    raise QuarkError(f"大文件下载失败：{last_error}")


def add_common(parser):
    parser.add_argument("--cookie-file", default=str(DEFAULT_COOKIE_FILE))
    parser.add_argument("--status-file", default=str(DEFAULT_STATUS_FILE))


def build_parser():
    parser = argparse.ArgumentParser(description="夸克 Web 长效会话与大文件下载")
    sub = parser.add_subparsers(dest="command", required=True)

    login_parser = sub.add_parser("login", help="二维码登录并保存 Web 会话")
    add_common(login_parser)
    login_parser.add_argument("--qr-png")
    login_parser.add_argument("--max-rounds", type=int, default=10)

    check_parser = sub.add_parser("check", help="校验 Web 会话")
    add_common(check_parser)

    keepalive_parser = sub.add_parser("keepalive", help="保活 Web 会话")
    add_common(keepalive_parser)

    status_parser = sub.add_parser("status", help="查看最近一次 Web 会话状态")
    add_common(status_parser)

    download_parser = sub.add_parser("download", help="下载单个大文件，支持断点续传")
    add_common(download_parser)
    download_parser.add_argument("--fid", required=True)
    download_parser.add_argument("--path", help="完整网盘路径（含文件名）；官方加密 FID 无法从搜索缓存解析时使用")
    download_parser.add_argument("--dir", required=True)
    download_parser.add_argument("--out")
    download_parser.add_argument("--connections", type=int, default=16)
    download_parser.add_argument("--max-attempts", type=int, default=6)

    loop_parser = sub.add_parser("loop", help="持续保活 Web 会话")
    add_common(loop_parser)
    loop_parser.add_argument("--interval", type=int, default=900)
    return parser


def main():
    args = build_parser().parse_args()
    cookie_file = Path(args.cookie_file).expanduser()
    status_file = Path(args.status_file).expanduser()

    if args.command == "login":
        login(cookie_file, status_file, args.qr_png, args.max_rounds)
    elif args.command in {"check", "keepalive"}:
        validate_cookie(cookie_file, status_file)
        log("Web 会话有效")
    elif args.command == "status":
        status = read_status(status_file)
        print(json.dumps(status, ensure_ascii=False))
        raise SystemExit(0 if status.get("valid") else 3)
    elif args.command == "download":
        target = download(
            cookie_file,
            status_file,
            args.fid,
            args.dir,
            args.out,
            args.connections,
            args.max_attempts,
            args.path,
        )
        print(target)
    elif args.command == "loop":
        if args.interval < 60:
            raise QuarkError("interval 不能小于 60 秒")
        while True:
            try:
                validate_cookie(cookie_file, status_file)
                log("Web 会话有效")
            except SessionExpired as error:
                log(str(error))
            time.sleep(args.interval)


if __name__ == "__main__":
    try:
        main()
    except SessionExpired as error:
        log(str(error))
        raise SystemExit(3)
    except QuarkError as error:
        log(f"错误：{error}")
        raise SystemExit(1)
    except KeyboardInterrupt:
        raise SystemExit(130)
