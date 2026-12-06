# 长效授权、Web 保活与大文件下载

## 适用范围

官方 CLI 支持 macOS、Linux 和 Windows；长效授权与大文件下载增强需要 Python 3，推荐 Linux、macOS 或 Windows WSL。大文件下载还需要 `aria2c`，systemd 保活仅适用于 Linux；macOS 可使用文末 cron 方案。

## 能力边界

`scripts/quark-token-refresh.py` 使用夸克官方接口轮换当前 agent 已授权的刷新令牌，并原子写回原配置。它不保存第二套账号，不依赖浏览器 Cookie，也不把刷新令牌发给第三方服务。

`scripts/quark-web-session.py` 使用一次二维码登录取得 Web Cookie，默认保存到 `~/.config/quark/cookie`（权限 `600`）。它定期调用网盘配置接口保活，并在下载大文件时使用夸克桌面客户端 UA 调用网页下载接口，绕过官方 CLI 的 50 MB 单文件限制；下载由 aria2c 执行，支持多连接和断点续传，签名地址过期时会自动刷新地址继续下载。

Web 下载签名 `__puus` 采用无需扫码的续签方式：保留 `__pus` 等登录 Cookie，只在续签请求中省略 `__puus`，请求配置接口后将返回的新 `Set-Cookie` 合并回文件。因此 `__puus` 到期不会触发扫码；只有底层登录 Cookie 被夸克撤销、改密或风控失效时才需要重新扫码。

两条链路互补：官方 refresh token 负责常规操作与 OpenList；Web Cookie 只负责大文件下载。Web 会话失效时重新扫码即可，不需要重新执行官方 Skill 授权。

自动续期不能保证永不过期。夸克撤销授权、修改账号密码、退出设备或触发风控时，官方令牌仍需重新授权；Web 会话被服务端强制失效时仍需重新扫码。

## 配置定位

脚本依次检查：

1. 环境变量 `QUARK_CONFIG` 指定的路径。
2. 当前 skill 目录下的 `qoder/config.json`、`hermes/config.json` 及其他 `*/config.json`。
3. `~/.quarkclouddrive/config.json`。
4. `~/.config/quarkclouddrive/config.json`。

只读取包含 `currentUserId`、`deviceId`、`accessToken` 和 `refreshToken` 的配置。写入时使用同目录锁文件，权限设为 `600`。

## 常用命令

```bash
# 查看实际使用的授权配置
python3 scripts/quark-token-refresh.py --print-config

# 校验当前访问令牌
python3 scripts/quark-token-refresh.py --check

# 轮换一次并同步 OpenList
python3 scripts/quark-token-refresh.py

# 只把当前令牌同步到 OpenList
python3 scripts/quark-token-refresh.py --sync-only

# 前台常驻，每 20 分钟续期一次
python3 scripts/quark-token-refresh.py --loop --interval 1200
```

## 重启恢复

授权配置、Web Cookie 和状态文件均保存在用户目录，重启不会丢失。两个 OAuth timer 与 Web timer 都启用 `Persistent=true`，重启后会补跑到期任务；OpenList 使用 `unless-stopped` 自动启动。Web 大文件通道在首次扫码完成后即可在重启后继续使用，无需每次重启或每次下载重新扫码。

## Web 大文件会话

首次使用：

```bash
python3 scripts/quark-web-session.py login --qr-png "$HOME/quark_web_login_qr.png"
```

日常检查与下载：

```bash
python3 scripts/quark-web-session.py status
python3 scripts/quark-web-session.py check
python3 scripts/quark-web-session.py download --fid "<文件FID>" --dir "<下载目录>" --connections 16
```

`status` 只读取 `~/.config/quark/web_session_status.json`，不输出 Cookie。`check` / `keepalive` 会校验会话并原子更新 Cookie；失效时退出码为 `3`，agent 应提示用户重新扫码，不得反复重试或输出 Cookie。`download` 会自动复用并保活已保存会话，禁止每次下载前执行 `login`。

`download --fid` 接受两种 ID：Web 原始 32 位十六进制 FID，或官方 Search/Browse Artifact 中的加密 FID。加密 FID 会通过本地搜索结果缓存取得完整路径，再逐级查询 Web 目录得到原始 FID；缓存中没有该文件时，显式传入 `--path "来自：分享/目录/文件名"`。不要手工转换 FID，也不要把 Cookie 或签名地址传给命令参数。

## systemd 常驻服务

将 `/ABSOLUTE/SKILL` 和 `YOUR_USER` 替换为实际值：

```ini
[Unit]
Description=Quark Skill token refresh
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=YOUR_USER
ExecStart=/usr/bin/python3 /ABSOLUTE/SKILL/scripts/quark-token-refresh.py --loop --interval 1200
Restart=always
RestartSec=30
UMask=0077
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

启用：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now quark-skill-token-refresh.service
```

## cron 替代方案

不适合 systemd 的环境可使用 cron，每 20 分钟执行一次：

```cron
*/20 * * * * /usr/bin/python3 /ABSOLUTE/SKILL/scripts/quark-token-refresh.py >/dev/null 2>&1
*/5 * * * * /usr/bin/python3 /ABSOLUTE/SKILL/scripts/quark-web-session.py keepalive >/dev/null 2>&1
```

## Web 会话保活 timer

将 `/ABSOLUTE/SKILL` 和 `YOUR_USER` 替换为实际值：

```ini
[Unit]
Description=Quark Web session keepalive
Wants=network-online.target
After=network-online.target
ConditionPathExists=%h/.config/quark/cookie

[Service]
Type=oneshot
User=YOUR_USER
ExecStart=/usr/bin/python3 /ABSOLUTE/SKILL/scripts/quark-web-session.py keepalive
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
```

```ini
[Unit]
Description=Run Quark Web session keepalive every 5 minutes

[Timer]
OnCalendar=*-*-* *:00/5:00
Persistent=true
RandomizedDelaySec=30
Unit=quark-web-session.service

[Install]
WantedBy=timers.target
```

启用：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now quark-web-session.timer
```

## OpenList 同步（可选）

未配置 OpenList 时，脚本只续期夸克令牌。需要同步时设置：

- `OPENLIST_URL`：例如 `http://127.0.0.1:5244`。
- `OPENLIST_TOKEN`：OpenList 管理令牌；也可写入 `~/.config/quark/openlist_token`。
- `OPENLIST_TOKEN_FILE`：自定义管理令牌路径。
- `QUARK_MOUNT`：OpenList 挂载点，默认 `/quark`。

目标存储必须使用 `QuarkOpen` 驱动。同步会把 `use_online_api` 设为 `false`，避免刷新令牌发送给第三方在线接口。

## 官方更新

增强版 `install.sh` 检测到 `scripts/quark-token-refresh.py` 时会跳过覆盖更新，避免删除长效续期和大文件能力。需要升级官方组件时，先备份 `SKILL.md`、`scripts/quark-token-refresh.py`、`scripts/quark-web-session.py` 和 `references/long-lived-auth.md`，移除 `scripts/quark-token-refresh.py` 后运行官方更新，再恢复这些文件。

## 安全与分发

- 不得把 `qoder/`、`hermes/`、`config.json`、`*.lock`、浏览/搜索缓存或任何令牌文件打入分发包。
- 不要打印访问令牌、刷新令牌、Cookie、签名下载地址或完整配置内容。
- Cookie、状态文件和管理令牌文件权限应为 `600`。
- 卸载常驻服务后，再按官方 skill 的卸载流程撤销授权。
