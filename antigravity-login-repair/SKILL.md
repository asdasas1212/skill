---
name: antigravity-login-repair
description: Diagnose and repair Google Antigravity sign-in failures on local computers and SSH hosts, including proxy inheritance, authorization-code exchange timeouts, callback failures, and browser error pages after successful login. Use for Antigravity login troubleshooting or persistent proxy setup; distinguish network failures from account eligibility restrictions.
---

# Antigravity 登录排障与持久代理

目标是让用户正常点击应用图标、连接 SSH 主机并完成登录。先确定失败阶段，再做与证据相符的修复；以应用最终认证状态验证结果。

## 前置条件和适用范围

- 有效的 Google 账号，且账号类型、年龄、关联地区和实际使用地点符合当前官方资格要求。需要时查阅[官方 FAQ](https://antigravity.google/docs/faq)。VPN 无法替代账号资格。
- 从执行登录的后台能稳定、保留 TLS 校验地访问 Google 登录及 Antigravity API。可用系统 VPN/TUN 或 HTTP CONNECT/mixed 代理；没有代理也能直连时不强制安装 VPN。
- 使用 SSH 时，原有 SSH 路由和认证本身可用；采用反向代理方案还需要允许回环远程端口转发，并保持本地电脑、代理和 SSH 会话在线。
- 本机有 Python 3.9+；网络探测需要 `curl`；SSH 诊断需要 OpenSSH。远端辅助诊断使用 Python 3.9+，没有时改用针对性 shell 检查，不为排障强装整个开发环境。
- 诊断脚本支持 macOS、Linux、Windows；远端进程环境检查面向 Linux。自动安装器限 macOS/Linux 的 bash、zsh，并要求当前应用提供所用的环境解析和 SSH 入口。Windows 使用平台参考流程，不能把 POSIX 安装器描述为已支持 Windows。

先读 [references/prerequisites.md](references/prerequisites.md)，判断是否缺网络或账号前置条件。

## 开始排查

脚本路径均相对此 skill。先运行只读诊断：

```bash
python3 scripts/doctor.py local --probe
```

SSH 问题由用户提供目标或从当前应用的连接记录获取，不能写死主机：

```bash
python3 scripts/doctor.py remote HOST --probe --auth-status
```

可传 `--ssh-config PATH`、`--control-socket PATH`，继续使用原来的跳板机、密钥和代理路由。`--auth-status` 仅查询当前本机/远端后台的内部只读状态接口，不读 OAuth 凭据文件；应用版本不兼容时回到日志和 UI。

需要分析已获取的日志时：

```bash
python3 scripts/doctor.py timeline PATH_TO_LOG
```

脚本只输出选择后的配置与结构化事件，不输出完整环境、原始 OAuth URL、授权码、令牌或账号邮箱。诊断报告仍可能含本机路径和目标别名，分享前复核；不要把用户实测报告提交进公共仓库。

## 根据证据选择分支

| 观察到的证据 | 行动 |
| --- | --- |
| 浏览器无法完成 Google 登录 | 排查本机网络、浏览器和代理；还没到远端 token 交换阶段。 |
| `callback_received` 后 token 接口超时 | 检查实际后台进程的代理、证书、时钟和接口路由；浏览器能联网不是后台能联网的证明。 |
| 本地 `Could not pass the sign-in callback on (TimeoutError)` | 先看远端是否已收到回调、是否随后成功。转发等待超时不等于 SSH 断了。 |
| 后续 `outcome=success` 且 `hasValidAuth=true` | 登录已经成功；解释错误页与后台状态不同步，不再反复授权或退出登录。 |
| `ineligible` / `not currently available in your location` | 进入账号资格分支。检查同一账号的官方地区信息和当前支持要求，不靠改 SSH 或轮换 VPN 反复试。 |
| 密码提示、`publickey`、`UNKNOWN port 65535` | 进入 SSH 认证/路由分支。VS Code 的旧连接仍活着不证明新建 SSH 认证正常，也不证明跳板机已坏。 |
| 证书尚未生效、系统时间明显异常 | 先修复已确认的时钟/同步故障；不关闭 TLS 校验。 |

具体分支见 [references/troubleshooting.md](references/troubleshooting.md)。需要核对本案例的证据和结论边界时读 [references/case-evidence.md](references/case-evidence.md)。

## 持久修复与减少反复操作

需要本机或 SSH 后台继承 HTTP 代理时，读 [references/network-setup.md](references/network-setup.md)，先预览安装计划：

```bash
python3 scripts/install_proxy.py
```

根据诊断确认需要后应用；有修复授权时直接完成，无需重复确认：

```bash
python3 scripts/install_proxy.py --apply
```

默认自动读取本机系统 HTTPS 代理，无法自动发现时可显式指定无凭据的 HTTP 代理：

```bash
python3 scripts/install_proxy.py --proxy http://127.0.0.1:PORT --apply
```

安装器只修改所选 shell 文件中自己的受控区块，并备份旧内容；不修改应用签名资源、全局 SSH 配置或其他产品。入口按当前 SSH 目的地建立专用反向隧道，不维护主机名单。原始 bootstrap/二进制上传 stdin 直接传给 SSH，不能为注入代理而消费或重写它。

已有应用专用代理入口或同一反向端口正在使用时，先复用、核对现有方案；需要迁移才安全退出旧应用会话并处理旧入口，避免两套 wrapper 争用端口。不要为追求“统一配置”替换已正常工作的方案。

远端旧 shell 配置可能覆盖注入的代理，旧后台也可能保留旧环境。必须检查**当前后台真实环境**；不要看到 wrapper 被调用就宣布全链路修好了。处理覆盖时，只在应用环境解析标记下修正代理；不能把所有远端终端统一改到依赖本机的回环端口。

为了减少登录等待：

- 探测实际使用的代理和实际 Google API 域名，定位错误代理、回环端口断开或慢节点；选择有证据支持的修复。
- 已成功时不重复授权；认证后头像、实验配置超时与认证失败分别报告。
- 正常图标启动、重连已有后台、新启动后台分别验证。未实际验证的新主机/操作系统不能宣称已经通过。
- 内部回调等待时间属于版本行为。不要为消除错误页盲改 `app.asar`、禁用签名校验或伪造登录成功；有官方配置才调整，必要时说明版本问题。

## 完成标准

1. 当前失败阶段、修复内容及其适用条件有证据。
2. 本机与远端分别检查实际后台环境和网络；一次无凭据 HTTP 400/401 只证明传输，不证明账号资格或登录成功。
3. 用户亲自完成 Google 登录后，确认当前 UI 或 `hasValidAuth=true`；没有最终认证证据时明确保留这一验证项，不声称已修好。
4. 持久配置经过普通图标启动/重连验证，且知道撤销方法；不打断有任务的远端后台。升级后的行为重新验证。

用户只需提供账号密码、验证码、CAPTCHA 或账号地区更正理由时，把对应交互交给用户；不要索取或代填虚假居住信息。官方说明与本案例记录分开，使用 Google 当前政策解释资格，使用日志解释本次故障。
