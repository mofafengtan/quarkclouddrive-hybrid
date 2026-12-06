# 夸克网盘大文件免扫码下载：突破 50MB 限制，自动续期，重启可用

解决夸克网盘官方 Skill 的 4 个高频问题：**单文件超过 50 MB 无法下载、下载大文件反复扫码、OAuth 令牌过期、重启后会话失效**。本项目基于夸克网盘官方 Skill 1.0.26 增强，保留官方全部网盘能力，实现一次扫码长期使用、自动续期、重启恢复和 aria2c 多连接断点续传。

## 解决的痛点

| 痛点 | 本方案 |
| --- | --- |
| 官方 CLI 单文件超过 50 MB 无法下载 | 使用 Web 桌面下载通道 + aria2c，支持多连接和断点续传 |
| OAuth 访问令牌会过期，需要反复授权 | 自动轮换 refresh token，原子写回官方授权配置 |
| Web 下载签名短期失效，每次下载都要扫码 | 一次扫码建立 Web 会话，之后无需扫码自动续签下载签名 |
| 重启容器或设备后会话失效 | 会话保存在用户目录，systemd timer 使用 `Persistent=true` 自动补跑 |
| Agent 拿到的是官方加密 FID，Web 接口无法直接使用 | 自动从 Search/Browse 缓存解析完整路径并转换为 Web FID，也支持 `--path` |
| Cookie、令牌散落，容易泄露 | 统一保存在用户配置目录，权限 `600`，分发包不包含任何凭据 |
| 下载中断后只能从头开始 | aria2c 自动续传，签名地址过期时刷新地址继续下载 |

## 核心能力

- **官方能力完整保留**：上传、下载、分享、转存、搜索、重命名、整理、AI 助手等。
- **双链路长效授权**：官方 OAuth 负责常规操作；Web Cookie 负责大文件下载。
- **一次扫码，长期使用**：只有底层登录被撤销、修改密码或触发风控时才需要重新扫码。
- **大文件下载**：绕过官方 CLI 的 50 MB 限制，默认 16 连接，支持断点续传。
- **重启恢复**：定时任务启用后，重启自动补跑，无需人工干预。
- **可选 OpenList 同步**：配置管理令牌后，可自动同步 `QuarkOpen` 挂载令牌。
- **安全默认值**：凭据文件权限 `600`，原子写入，Cookie 仅发送给受信任的夸克/阿里域名。

## 与官方 Skill 的区别

| 维度 | 官方 Skill | 本增强版 |
| --- | --- | --- |
| 官方网盘能力 | 完整提供 | 完整保留，不改变原有命令和参数 |
| 访问令牌 | 依赖官方授权流程 | 增加 refresh token 自动轮换与原子写回 |
| 大文件下载 | 服务端限制单文件 50 MB | 增加 Web 桌面下载通道，支持大文件 |
| 下载方式 | 官方单连接下载 | aria2c 多连接、断点续传、签名地址自动刷新 |
| Web 登录态 | 不涉及 | 一次扫码建立长效会话，免扫码续签下载签名 |
| 重启恢复 | 取决于官方授权配置 | 增加 systemd/cron 持久化保活 |
| FID 兼容 | 使用官方加密 FID | 自动将加密 FID 解析为 Web 原始 FID |
| OpenList | 需自行维护令牌 | 可选自动同步 `QuarkOpen` 挂载令牌 |
| 安装更新 | 官方覆盖更新 | 自定义保护逻辑，避免升级时删除增强脚本 |

## 实现方式

本方案由两条互补链路组成：

1. **官方 OAuth 链路**
   - 定位当前 Agent 的官方授权配置。
   - 使用官方签名请求调用 `access_token/rotate` 接口轮换 refresh token。
   - 通过文件锁和原子写入更新配置，避免并发覆盖。
   - 可选同步 OpenList `QuarkOpen` 驱动令牌。

2. **Web 大文件链路**
   - 首次二维码登录取得 Web Cookie，保存到用户配置目录。
   - 保活时保留底层登录 Cookie，仅省略短期下载签名 `__puus`，请求配置接口获取新签名并合并 `Set-Cookie`。
   - 下载时使用桌面客户端 UA 调用 Web 文件下载接口获取签名地址。
   - aria2c 执行多连接下载；失败后重新保活、刷新签名地址并续传。
   - Cookie 头仅发送给受信任的夸克、UC 和阿里域名。

3. **FID 自动解析**
   - 官方 Search/Browse Artifact 中保存了加密 FID 和完整路径。
   - 脚本读取本地缓存，逐级调用 Web 目录接口，将路径解析为 32 位原始 Web FID。
   - 缓存缺失时可通过 `--path` 显式指定完整路径。

4. **重启恢复**
   - Cookie、状态文件和授权配置均保存在用户目录。
   - systemd timer 使用 `Persistent=true`，重启后自动补跑保活任务。
   - 无 systemd 的环境可使用 cron 每 5 分钟执行 Web 保活。

## 组件说明

| 文件 | 作用 |
| --- | --- |
| `scripts/quark-drive.cjs` | 官方 CLI 运行时 |
| `scripts/quark-token-refresh.py` | OAuth refresh token 轮换、校验和 OpenList 同步 |
| `scripts/quark-web-session.py` | Web 扫码会话、免扫码保活、FID 解析和 aria2c 大文件下载 |
| `scripts/install.sh` | 环境检测与安装/升级检查 |
| `references/long-lived-auth.md` | 长效授权、Web 保活、systemd/cron 部署详解 |

## 环境要求

- Node.js 16+
- Python 3
- `aria2c`（仅大文件下载需要）
- 推荐 Linux、macOS 或 Windows WSL
- systemd 保活仅适用于 Linux；macOS 可使用 cron

Debian/Ubuntu 安装依赖：

```bash
sudo apt-get install -y python3 aria2
```

macOS 安装依赖：

```bash
brew install python aria2
```

## 安装

1. 将 ZIP 解压到 Agent 的全局 skills 目录，例如 `~/.qoder/skills/quarkclouddrive`。
2. 进入 Skill 目录执行：

```bash
bash scripts/install.sh
node scripts/quark-drive.cjs --help
```

增强版 `install.sh` 检测到自定义续期脚本后会跳过官方覆盖更新，避免删除增强能力。升级官方组件前请先阅读 `references/long-lived-auth.md` 的“官方更新”章节。

## 首次授权

先完成官方 Skill 授权，再建立一次 Web 大文件会话：

```bash
node scripts/quark-drive.cjs login
python3 scripts/quark-web-session.py login --qr-png "$HOME/quark_web_login_qr.png"
```

Web 会话默认保存在：

```text
~/.config/quark/cookie
~/.config/quark/web_session_status.json
```

## 日常使用

检查会话：

```bash
python3 scripts/quark-web-session.py status
python3 scripts/quark-web-session.py check
python3 scripts/quark-token-refresh.py --check
```

下载大文件：

```bash
python3 scripts/quark-web-session.py download \
  --fid "<官方加密FID或Web原始FID>" \
  --dir "<下载目录>" \
  --connections 16
```

如果官方加密 FID 不在本地 Search/Browse 缓存中，可显式传入完整路径：

```bash
python3 scripts/quark-web-session.py download \
  --fid "<官方加密FID>" \
  --path "来自：分享/目录/文件名" \
  --dir "<下载目录>"
```

`download` 会自动保活并续签下载签名，**不要每次下载前执行 `login`**。

## 无人值守保活

Linux systemd 示例见 [references/long-lived-auth.md](references/long-lived-auth.md)。核心要求：

- Web 会话每 5 分钟保活一次。
- OAuth 令牌每 20 分钟检查/轮换一次。
- Timer 设置 `Persistent=true`，重启后补跑。
- 服务使用普通用户运行，凭据文件保持 `600`。

cron 替代方案：

```cron
*/5 * * * * /usr/bin/python3 /ABSOLUTE/SKILL/scripts/quark-web-session.py keepalive >/dev/null 2>&1
*/20 * * * * /usr/bin/python3 /ABSOLUTE/SKILL/scripts/quark-token-refresh.py >/dev/null 2>&1
```

## 资源占用

- 待机：无独立常驻进程，内存可忽略。
- 单次保活：约 22–23 MiB 内存，耗时不到 1 秒。
- 16 连接下载：Python + aria2c 峰值约 45–50 MiB，下载后释放。
- OpenList 容器：约 20 MiB 内存，可选。

## 安全与边界

- 不得把 `config.json`、Cookie、令牌、搜索缓存或签名下载地址打入分发包。
- 自动续期不能对抗夸克主动撤销授权、修改密码、退出设备或账号风控。
- Web 底层登录失效时只需重新扫码，不影响官方 OAuth 授权。
- 本方案是官方 Skill 的本地增强，不保证服务端接口永久不变。

## 分发检查清单

- [ ] 不包含 `qoder/`、`hermes/`、`browse/`、`search/` 缓存
- [ ] 不包含 `config.json`、`*.lock`、Cookie、令牌文件
- [ ] 不包含本机用户名、绝对路径、测试文件
- [ ] `SKILL.md`、README 和 references 中的路径均为占位符或用户相对路径
- [ ] ZIP 通过完整性测试和敏感信息扫描
