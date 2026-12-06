#!/usr/bin/env python3
import argparse
import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None

SKILL_ROOT = Path(__file__).resolve().parent.parent
OPEN_API = "https://open-api-drive.quark.cn"
CLIENT_ID = "third_party_agent"
SIGN_KEY = "cf134812e2de4032bd1cb7c3727e84b3"
DEFAULT_OPENLIST = "http://127.0.0.1:5244"
DEFAULT_TOKEN_FILE = Path.home() / ".config/quark/openlist_token"


def log(message):
    print(datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"), message, flush=True)


def config_candidates():
    configured = os.environ.get("QUARK_CONFIG")
    if configured:
        return [Path(configured).expanduser()]
    candidates = [
        SKILL_ROOT / "qoder" / "config.json",
        SKILL_ROOT / "hermes" / "config.json",
        Path.home() / ".quarkclouddrive" / "config.json",
        Path.home() / ".config" / "quarkclouddrive" / "config.json",
    ]
    candidates.extend(sorted(SKILL_ROOT.glob("*/config.json")))
    return candidates


def valid_config(data):
    if not isinstance(data, dict):
        return False
    uid = data.get("currentUserId")
    account = data.get(uid, {}) if isinstance(uid, str) else {}
    return bool(
        data.get("deviceId")
        and isinstance(account, dict)
        and account.get("accessToken")
        and account.get("refreshToken")
    )


def load_config():
    for path in config_candidates():
        if not path.is_file():
            continue
        try:
            with path.open() as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if valid_config(data):
            return path, data
    raise RuntimeError("未找到有效的夸克授权配置，请先完成官方 Skill 授权")


def atomic_json_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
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


def signed_request(method, path, access_token=None, body=None):
    timestamp = str(int(time.time() * 1000))
    token = sha256(f"{method}&{path}&{timestamp}&{SIGN_KEY}".encode()).hexdigest()
    params = {"req_id": str(uuid.uuid4())}
    if access_token:
        params["access_token"] = access_token
    url = OPEN_API + path + "?" + urllib.parse.urlencode(params)
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "quark-skill-token-refresh/1.0",
        "x-pan-client-id": CLIENT_ID,
        "x-pan-tm": timestamp,
        "x-pan-token": token,
    }
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def check_access(access_token):
    result = signed_request("GET", "/open/v1/user/info", access_token=access_token)
    if result.get("status") != 0 or result.get("errno") != 0:
        raise RuntimeError(f"夸克令牌校验失败: status={result.get('status')} errno={result.get('errno')}")
    user_id = result.get("data", {}).get("user_id")
    if not user_id:
        raise RuntimeError("夸克令牌校验未返回用户标识")
    return user_id


def rotate(config_path, config):
    uid = config["currentUserId"]
    account = config[uid]
    result = signed_request(
        "POST",
        "/agent/v1/oauth/access_token/rotate",
        body={
            "refresh_token": account["refreshToken"],
            "device_id": config["deviceId"],
        },
    )
    if result.get("status") != 0 or result.get("errno") != 0:
        raise RuntimeError(
            f"夸克令牌轮换失败: status={result.get('status')} errno={result.get('errno')} "
            f"error={result.get('error_info', '')}"
        )
    data = result.get("data", {})
    access = data.get("access_token") or data.get("accessToken")
    refresh = data.get("refresh_token") or data.get("refreshToken")
    if not access or not refresh:
        raise RuntimeError("夸克令牌轮换响应缺少新令牌")
    account["accessToken"] = access
    account["refreshToken"] = refresh
    account["update_time"] = int(time.time() * 1000)
    for agent in config.get("agent_auth", {}).values():
        if isinstance(agent, dict) and agent.get("userId") == uid:
            agent["login_time"] = account["update_time"]
    atomic_json_write(config_path, config)
    expiry = {key: data[key] for key in ("expires_in", "expires_at", "expire_at", "token_type") if key in data}
    log(f"令牌已轮换；有效期信息={expiry or '未提供'}")
    return access, refresh


def openlist_settings():
    token = os.environ.get("OPENLIST_TOKEN", "").strip()
    token_file = Path(os.environ.get("OPENLIST_TOKEN_FILE", str(DEFAULT_TOKEN_FILE))).expanduser()
    if not token and token_file.is_file():
        token = token_file.read_text().strip()
    if token.startswith("Admin token:"):
        token = token.split(":", 1)[1].strip()
    url = os.environ.get("OPENLIST_URL", "").strip()
    if not url and token:
        url = DEFAULT_OPENLIST
    if not url or not token:
        return None
    return url.rstrip("/"), token, os.environ.get("QUARK_MOUNT", "/quark")


def openlist_request(url, token, path, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        url + path,
        data=data,
        method=method,
        headers={"Authorization": token, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.loads(response.read())
    if result.get("code") != 200:
        raise RuntimeError(f"OpenList {path} 失败: code={result.get('code')} message={result.get('message')}")
    return result


def sync_openlist(access, refresh):
    settings = openlist_settings()
    if not settings:
        log("未配置 OpenList，跳过挂载同步")
        return
    url, token, mount_path = settings
    result = openlist_request(url, token, "/api/admin/storage/list")
    storage = next(
        (item for item in result.get("data", {}).get("content", []) if item.get("mount_path") == mount_path),
        None,
    )
    if not storage:
        raise RuntimeError(f"OpenList 中不存在挂载点 {mount_path}")
    if storage.get("driver") != "QuarkOpen":
        raise RuntimeError(f"OpenList 挂载点 {mount_path} 的驱动不是 QuarkOpen")
    addition = json.loads(storage["addition"])
    addition.update({
        "access_token": access,
        "refresh_token": refresh,
        "app_id": CLIENT_ID,
        "sign_key": SIGN_KEY,
        "use_online_api": False,
    })
    openlist_request(
        url,
        token,
        "/api/admin/storage/update",
        method="POST",
        body={
            "id": storage["id"],
            "mount_path": mount_path,
            "order": storage.get("order", 0),
            "driver": "QuarkOpen",
            "addition": json.dumps(addition, ensure_ascii=False),
            "status": "work",
        },
    )
    log(f"OpenList 挂载点 {mount_path} 已同步")


def run_once(sync_only=False, check_only=False):
    config_path, config = load_config()
    uid = config["currentUserId"]
    if check_only:
        check_access(config[uid]["accessToken"])
        log("夸克访问令牌有效")
        return
    lock_path = config_path.with_suffix(".lock")
    with lock_path.open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        os.chmod(lock_path, 0o600)
        config = json.loads(config_path.read_text())
        uid = config["currentUserId"]
        if sync_only:
            access = config[uid]["accessToken"]
            refresh = config[uid]["refreshToken"]
        else:
            access, refresh = rotate(config_path, config)
            if check_access(access) != uid:
                raise RuntimeError("令牌轮换后用户标识发生变化")
        sync_openlist(access, refresh)


def main():
    if fcntl is None:
        raise RuntimeError("长效授权增强需要 Linux、macOS 或 Windows WSL 环境")
    parser = argparse.ArgumentParser(description="夸克官方 Skill 长效授权续期")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只校验当前访问令牌")
    mode.add_argument("--sync-only", action="store_true", help="只同步当前令牌到 OpenList")
    mode.add_argument("--print-config", action="store_true", help="输出当前授权的配置路径")
    parser.add_argument("--loop", action="store_true", help="持续循环续期")
    parser.add_argument("--interval", type=int, default=1200, help="循环间隔秒数，默认 1200")
    args = parser.parse_args()

    if args.print_config:
        print(load_config()[0])
        return
    if args.loop:
        if args.interval < 60:
            raise RuntimeError("循环间隔不能小于 60 秒")
        while True:
            try:
                run_once()
            except Exception as error:
                log(f"续期失败: {error}")
            time.sleep(args.interval)
    run_once(sync_only=args.sync_only, check_only=args.check)


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as error:
        log(f"HTTP 错误 {error.code}")
        raise SystemExit(1)
    except Exception as error:
        log(f"错误: {error}")
        raise SystemExit(1)
