# 按失败阶段排查

## 1. 授权码交换超时

典型信息：`Sign-in failed while exchanging authorization code`、`Post "https://oauth2.googleapis.com/token": context deadline exceeded`。

`callback_received` 表示后台收到浏览器回调；随后的 `code_exchanged` 才表示成功拿到令牌。后台是本机还是 SSH 远端决定了要检查哪台机器。

排查顺序：

1. 当前实际 `language_server` 版本、PID 和代理变量。Linux 只读取 `/proc/PID/environ` 中需要的项，不打印全环境。本机当前终端的环境不能代替 GUI 或既有后台环境。
2. 实际代理的 TCP 监听和无凭据 token 探测；分别识别拒绝连接、连接超时、证书/时钟错误和慢响应。
3. 对照 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY` 的大小写形式，以及 `NO_PROXY`。
4. 检查远端 shell 是否把注入值换成旧代理；新旧后台复用是否导致配置没有进入当前进程。

修复作用于对应应用/后台。不要复制 OAuth 凭据，不清空用户配置或反复要求用户重新登录来代替网络验证。

## 2. 浏览器显示没登录完，但应用随后登录成功

典型错误页：`Sign-in didn't finish`、`Antigravity couldn't reach <host> to finish signing in`。本地日志可能出现 `Could not pass the sign-in callback on (TimeoutError)`。

这段提示不证明 SSH 真断了。在已观察的版本中，本地回调转发可以先超时，远端却继续交换授权码和验证账号。按同一次 attempt 和时间顺序核对：

1. 远端是否 `callback_received`？
2. 后来是否 `code_exchanged`？
3. 是否 `done ... outcome=success`？
4. 当前 `GetAuthStatus` 是否 `authResult.hasValidAuth=true`，或应用 UI 是否已能正常使用？

有最终成功证据就停止重复授权，告诉用户可以关闭旧错误页。没有收到回调、或最终失败时继续排查 SSH/SOCKS/回环转发。

跨机器日志的时区可能不同。优先使用同次 attempt 的 `ms_to_callback`、`ms_code_exchanged`、`ms_total` 和当前状态；需要合并时间线时先对齐时钟和时区。

减少等待应修复慢链路：比较当前实际代理与预期隧道、检查 Google API 分流和节点延迟。不能只把客户端超时调长就宣布网络修好，也不随意补丁修改应用签名资源。

## 3. 登录成功交换令牌后，账号不符合资格

典型证据：`failure_kind=ineligible`、`reason=ineligible`、`not currently available in your location`。

这是认证后的资格判断。网络修复让请求到达这一步，并不保证服务允许使用。按 prerequisites 的账号分支查询当前规则和同一账号的关联地区。

区分三种结论：

- 已确认：现在账号关联地区是什么，当前返回的拒绝原因是什么。
- 尚未确认：Google 何时、基于什么记录改变了地区。
- 不成立的推断：只因升级和报错先后发生就认定升级改区；只因代理出口美国就认定账号资格正常。

只有地区记录与真实情况不符时申请官方更正。账号类型、年龄、管理员政策等其他要求以当前官方说明和返回信息为准，不一概归为 IP 问题。

## 4. SSH 要密码、重连失败

先确认是哪个阶段要求认证：目标、跳板机、私钥口令还是应用 askpass。不索取密码或私钥。

旧编辑器窗口可能复用已认证连接；新建连接失败与旧窗口继续工作可以同时发生。用有限超时、不交互的探测比对**同一套 SSH 配置**。外层 `BatchMode=yes` 不自动作用于 ProxyCommand 内层 SSH；辅助脚本禁止 GUI askpass 并给整个探测设超时，必要时检查嵌套命令。

Antigravity 取消连接可能向整组进程发信号。专用 wrapper 使用隔离会话并只转发给本次 SSH 子进程，避免误伤共享 ProxyCommand。不要终止 VS Code、Codex 或其他应用的连接进行测试。

## 5. 后台环境被 shell 或既有进程覆盖

例如预期反向端口为 `R`，实际后台却使用旧端口 `Q`。能看到 wrapper 被调用不表示它最终获胜。

检查 shell 配置中的无条件 export、应用启动日志的环境解析，以及当前后台是否早于配置修改启动。修复时：

- 保留公司内网等已有 NO_PROXY，但排除误匹配 Google 的条目。
- 只在 `ANTIGRAVITY_RESOLVING_ENVIRONMENT=1` 且带有 wrapper 的 `ANTIGRAVITY_REMOTE_PROXY_URL` 时，在 shell 配置最后恢复正确代理。
- 该例外修复的示例在 network-setup；它不是给每台新机器无条件安装全局代理。
- 后台需重启才能变更环境时，先查是否有任务，使用应用正常断开/重启机制。不能直接杀掉用户正在运行的代理任务。

## 6. 最终认证状态接口

已观察版本的发现文件位于 `~/.gemini/antigravity/daemon/ls_*.json`，包含 PID、httpPort 和运行期 CSRF token。使用本机回环接口：

`POST /exa.language_server_pb.LanguageServerService/GetAuthStatus`

请求头为 `content-type: application/json`、`connect-protocol-version: 1`、`x-codeium-csrf-token: <运行期值>`，body 为 `{}`。先核对 PID 存活且确为 Antigravity `language_server`；运行期 token 只在内存里用于回环诊断，不输出、不持久化、不当作 OAuth 凭据导出。

这是版本相关内部接口，不是稳定公开 API。不兼容、没有权限或平台无法可靠核对 PID 时，退回应用 UI 和已脱敏日志，不绕过认证。

## 有限重试和退出条件

对同一失败链路完成一次诊断、一次有依据的修改和一次验证；只有出现新证据才扩大排查。必要的用户登录可重试一次，避免连续弹出 Google 授权页面。已认证成功时停止授权重试；账号资格拒绝时停止网络轮换；离线主机不继续探测；有任务的后台不强制重启。
