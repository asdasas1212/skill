# 前置条件与平台边界

## 网络

VPN 不是固定品牌依赖。有稳定合法直连就不必加代理；没有时需要系统 VPN/TUN 或可供后台使用的 HTTP CONNECT/mixed 端口。浏览器插件代理通常只覆盖浏览器，Go 后台、SSH 远端和安装下载不一定继承。

检查以下事实，不能以“软件已经打开”代替：

- 代理监听地址、端口和协议正确；HTTP、SOCKS 端口不能混用。
- macOS 系统 HTTPS 代理可由 `scutil --proxy` 查询；Linux 常见来源是环境变量或 GNOME 手动代理；Windows 有用户系统代理设置，也可能由 WinHTTP/其他网络栈单独处理。
- PAC、浏览器扩展、自动选择脚本不等价于固定 HTTP CONNECT 端点。当前辅助安装器不解析 PAC；使用有效的显式 HTTP 代理或受支持的系统 VPN。
- `NO_PROXY` 应让 localhost/回环请求直连，但不能错误绕过 Google 登录/API 域名。
- 远端 `127.0.0.1` 是远端自己。指向该地址的代理必须在远端有实际监听，不能直接复制本机代理端口。
- HTTP_PROXY 与 HTTPS_PROXY 的名字不意味着代理端点本身要使用 HTTPS。常见 mixed/HTTP 代理是 `http://127.0.0.1:PORT`，通过 CONNECT 承载 HTTPS；保持目标 TLS 校验。

辅助探测会向 Google token 接口发送不含账号凭据的空 POST。快速 HTTP 400 是预期的协议拒绝，可以证明本次 DNS/代理/TLS/HTTP 往返成功；它不证明用户授权、模型调用或服务资格。

## 账号

访问当前[官方 FAQ](https://antigravity.google/docs/faq)确认支持地区、年龄、账号类型及其他要求，不把会变化的完整国家名单固定进技能。

地区拒绝时，使用登录失败的**同一账号**检查：

- [Google 条款页](https://policies.google.com/terms)
- [账号关联地区更改请求](https://policies.google.com/country-association-form)
- [Google 对地区判定的说明](https://policies.google.com/faq)

付款资料、Google Play 国家、浏览器语言、代理出口和账号关联地区是不同信息。优先读取“您的账号关联地区为”这个明确字段，而不是把条款页下拉框当作完整账号状态。涉及多个 Google 账号时核对选择，不输出邮箱。

代理出口显示支持地区，不代表账号关联地区、实际使用地点及全部服务判断都已满足要求。Google 说明关联地区可能随长期使用情况变化；没有变更记录时，不推断某次 SSH 登录或某个配置修改触发了改区。

只申请与事实一致的地区更正；不保证 Google 处理时限、申请获批或产品立即开通。不要更改付款信息、伪造居住证明或绕过资格检查。

## SSH 和时钟

先确认原有 SSH 配置中的新连接可以完成认证。保持目标别名、端口、IdentityFile、ProxyJump、ProxyCommand 和自定义 `-F` 配置文件。不能为了解决一个目标而替换整份 SSH 配置。

反向代理方案需要：

- 远端 sshd 允许所需的 TCP forwarding。
- 远端回环端口没有被其他隧道占用。
- Mac/Linux 本机、HTTP 代理和 SSH 控制连接在线。它不能让远端在本机离线后继续依赖本机代理。
- 不向所有网卡发布代理端口，不启用 GatewayPorts。

系统时间应准确，TLS 证书处于有效期。临时校时与持久时间同步分别验证；只改了一次时间不能宣称重启后仍正常。

## 平台验证范围

| 平台 | 本技能提供 | 验证边界 |
| --- | --- | --- |
| macOS 本机 | 系统代理发现、结构化日志诊断、bash/zsh 安装与撤销、OpenSSH wrapper | 本案例有 GUI 实际使用证据；新版通用脚本另有隔离验证，仍须实际登录验收。 |
| Linux 本机 | 环境变量/GNOME 代理发现；检测到应用能力后可安装 POSIX 入口 | 本机 GUI 与发行版差异需实机验证；不把 macOS 结论直接套用。 |
| Windows 本机 | 系统代理发现、网络/日志诊断、平台操作指引 | 没有自动安装或原生 Windows SSH wrapper；优先官方代理/系统 VPN 配置并验证实际后台。 |
| Linux SSH 远端 | `/proc` 中选择性读取代理、时钟、日志、可选认证状态探测 | 使用用户现有 SSH；其他远端 OS 需改用对应进程/日志工具。 |
