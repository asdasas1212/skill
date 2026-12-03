# 持久代理配置

## 选择路径

有稳定系统 VPN/TUN 且后台接口探测正常时，保留现有方式。仅浏览器走代理、GUI 后台未继承代理时，再采用应用环境入口。

提供的安装器检测应用资源中是否存在 `ANTIGRAVITY_RESOLVING_ENVIRONMENT` 和 `ANTIGRAVITY_SSH_BIN`。这只是能力线索，不代表版本行为已经实测；安装后仍要在正常启动日志里确认实际调用。

```bash
python3 scripts/install_proxy.py
python3 scripts/install_proxy.py --apply
```

macOS 默认检测 `/Applications/Antigravity.app` 和用户 Applications；Linux 检测常见资源目录。自定义位置传 `--app-asar PATH`。不支持的 shell/平台、未检测到能力时停止自动安装，按当前官方配置或应用源码选择方法，不能为了绕过检查静默改用全局代理。

自动发现不到固定 HTTP 端口：

```bash
python3 scripts/install_proxy.py --proxy http://127.0.0.1:PORT --apply
```

本脚本的反向隧道只自动处理无凭据 HTTP CONNECT 端点。HTTPS 代理自身的 TLS 名称校验、SOCKS 和需要账号密码的代理应使用相应受支持的原生配置，不能直接替换 URL 协议凑合。

## 安装行为

- bash 使用现有的第一个登录文件，或创建 `.bash_profile`；zsh 在 `.zshrc` 的末尾放受控区块。自定义 ZDOTDIR 使用 `--profile PATH`。
- 仅在应用环境解析标记为 1 时执行环境脚本；普通终端不被设置成该代理。
- 本机配置放用户自己的应用支持/配置目录，路径由本机生成，不发布作者 home 路径。
- 自动读取当前系统代理；远端反向监听默认为 `127.0.0.1:17897`，可用 `--remote-port` 调整。
- 通过 `ANTIGRAVITY_SSH_BIN` 选择 wrapper，保留普通图标启动方式。
- wrapper 只拦截已知 bootstrap 形状 `-D ... -- HOST sh -s`，其他调用直接委托真实 OpenSSH。
- 使用完整有效 SSH 路由计算专用控制连接，不维护主机列表，不把跳板机当作登录目标。
- bootstrap stdin 原样流入 SSH；保持端口仅回环监听、代理目标 TLS 校验和原有 SSH 认证。
- 连接终止只转发给本次 SSH 子进程；不向共享跳板机进程组发送取消信号。

远端监听被占用或转发被 sshd 禁止时必须报错，不能悄悄继续使用另一个不明代理。调整端口前核对旧隧道和使用它的后台，不删除其他应用的连接。

## 远端旧配置覆盖的例外修复

首先用 `doctor.py remote` 核对实际后台代理。只有证实 shell 中的旧 export 覆盖了正确隧道，才备份并在该远端 shell **最后执行的位置**加入：

```sh
# >>> antigravity-remote-proxy-guard >>>
if [ "${ANTIGRAVITY_RESOLVING_ENVIRONMENT:-}" = "1" ] &&
   [ -n "${ANTIGRAVITY_REMOTE_PROXY_URL:-}" ]; then
    export HTTP_PROXY="$ANTIGRAVITY_REMOTE_PROXY_URL"
    export HTTPS_PROXY="$ANTIGRAVITY_REMOTE_PROXY_URL"
    export ALL_PROXY="$ANTIGRAVITY_REMOTE_PROXY_URL"
    export http_proxy="$ANTIGRAVITY_REMOTE_PROXY_URL"
    export https_proxy="$ANTIGRAVITY_REMOTE_PROXY_URL"
    export all_proxy="$ANTIGRAVITY_REMOTE_PROXY_URL"
fi
# <<< antigravity-remote-proxy-guard <<<
```

wrapper 只传递标记和 URL，不自动修改远端配置文件。上面区块需要在已确认冲突的对应主机上由代理处理，不要求用户每次手工配置；没有冲突的新主机通常只需要通用 wrapper。不要承诺所有 shell 和已有配置都无需验证。

已有后台仍保留原环境。使用应用的安全重启机制后再次检查当前进程，不只检查新终端。

## Windows

`doctor.py local --probe` 可以读用户系统代理和做传输探测，但当前没有 Windows 自动安装器。

优先检查 Antigravity 当前版本支持的代理设置或系统 VPN/TUN，确认实际后台也被覆盖。若使用用户环境变量，须先确认其作用范围符合用户意图，设置后完全退出并从更新后的桌面环境启动；父进程仍持有旧环境时只开新窗口不生效。

原生 Windows OpenSSH 不应假设支持 POSIX 的 ControlMaster/ControlPath 方案。远端代理需要系统已有的受支持方案，或经验证的独立转发进程及生命周期管理；不把本技能 POSIX wrapper 直接装到 Windows。使用 WSL 时分清 Windows GUI、本机代理地址和 WSL 网络命名空间。

## 验证和撤销

先检查用户任务是否空闲，再完整退出/正常打开应用，连接测试目标，确认实际 wrapper、实际后台代理、无凭据网络探测和最终登录状态。新的主机、应用升级、shell 或代理变更后都应重新核对相关链路。

安装器可以安全撤销自己的 shell 区块：

```bash
python3 scripts/install_proxy.py --uninstall
python3 scripts/install_proxy.py --uninstall --apply
```

它保留脚本和备份，不删除用户文件，也不停止控制连接。应用正常退出后专用空闲连接会按 ControlPersist 策略退出；仍有活动会话时不强行结束。
