# Trading-R1 隔离体验

核实日期：2026-11-22。

## 当前状态

- 已从官方 PyPI 安装 `trading-r1==0.1.2`，使用独立的 Python 3.12.10 虚拟环境，没有修改 stock-ledger 后端环境。
- 已隔离安装 Bun 1.4.5 Windows x64，按官方 `SHASUMS256.txt` 校验，`bun --version` 和 `bun --revision` 均通过。
- `pip check` 通过，返回 `No broken requirements found.`。
- **原版客户端在 Windows 不能启动**：`trading-r1 --version`、`trading-r1 --help` 均返回退出码 1，错误为 `ModuleNotFoundError: No module named 'fcntl'`，来自官方 `trading_r1/state/fileio.py:9`。因此没有成功打开界面，也没有完成联网投研体验。
- 官方 `install.sh` 明确要求 Linux 或 macOS；除了文件锁，原版还使用 `signal.SIGHUP`、`os.getuid()`、`os.O_NOFOLLOW` 等 POSIX 接口。没有通过移除文件锁或伪造权限检查来绕过这些限制。
- 用户随后授权安装 WSL，并要求将 Trading-R1 移出 stock-ledger；原 Windows 隔离安装已整体迁入同级独立目录的 `windows-archive`，安装记录 SHA256 保持一致。
- 已安装微软官方 WSL 3.0.5.0（内核 6.18.58.1-1），安装包 SHA256 与官方发布一致，Microsoft Corporation 签名校验通过。
- 已启用 VirtualMachinePlatform 和 Microsoft-Windows-Subsystem-Linux，安装返回需要重启，当前仍有待重启状态。没有自动重启电脑。
- Ubuntu 尚未安装，Linux 版 Trading-R1 尚未安装或验证；目前不能将 Windows 归档视为可运行的 Linux 客户端。

## 已安装路径

- 独立根目录：`D:\LWH\web\project\trading-r1`，原 `stock-ledger\.tools\trading-r1` 已不存在。
- Windows 旧安装归档：`D:\LWH\web\project\trading-r1\windows-archive`，其中包含 `venv`、`runtime`、`cache`、`install-report.json` 和旧只读诊断脚本。
- 归档不是 Linux 运行时；Windows 虚拟环境的部分入口可能保留旧绝对路径，不能把整体迁移当成重新安装成功。
- WSL 安装包和日志：`D:\LWH\web\project\trading-r1\cache`。
- 独立目录说明：`D:\LWH\web\project\trading-r1\README.md`。
- 未修改 stock-ledger 后端依赖，没有将 Trading-R1 加入系统 PATH；WSL 安装本身会注册微软系统组件。

官方 wheel SHA256：`e70b82a0378792bfc9df8a51122edd9b2f50c4523bd3dfe507ec13197da82da5`。

Bun Windows x64 压缩包 SHA256：`815ab45ec7f549abf87e6869584b506eab088e24225683957b7e150b47d6de30`。

先保存工作并手动重启 Windows，再复查 WSL 状态：

```powershell
wsl --version
wsl --status
wsl --list --verbose
```

## Linux 体验准备

WSL 是 Linux 运行平台，仍需要安装一个 Linux 发行版，建议 Ubuntu 24.04 LTS。系统组件重启生效后再继续安装，计划将 Ubuntu 的 Linux 虚拟磁盘放在同级 `trading-r1\wsl` 目录，使 Linux 运行时与状态也独立于 stock-ledger；该布局尚未创建。

当前 `wsl --status` 提示虚拟化未启用，但系统仍待重启，不能据此单独断言 BIOS 有问题。如果重启后仍失败，再检查固件的 Intel VT-x 或虚拟机宿主机的嵌套虚拟化。没有更改 BIOS 或关闭安全防护。

下面是 **Linux 运行时安装完成后的启动示例，尚未在本机验证**。Linux 版需要自己的 Python >= 3.12 和 Bun，不能复用 Windows 虚拟环境及 Bun 可执行文件。

建议安装、密钥与状态保存在 Linux 用户自己的 `$HOME/.local/share/trading-r1-experience`，不要默认放在 `/mnt/d`。原版要求密钥和后端令牌文件仅限所有者读取，默认 NTFS 挂载的权限语义可能不满足检查。

```bash
EXPERIENCE="$HOME/.local/share/trading-r1-experience"
export TR1_HOME="$EXPERIENCE/data"
export TR1_REPORTS_DIR="$EXPERIENCE/reports"
export TR1_PROFILE=tauric
export TR1_PORT=18531
export PATH="$EXPERIENCE/bun/bin:$EXPERIENCE/venv/bin:$PATH"
unset TAURIC_API_KEY OPENAI_API_KEY ANTHROPIC_API_KEY GEMINI_API_KEY GOOGLE_API_KEY
unset TR1_TAURIC_API_KEY TR1_TAURIC_BASE_URL TR1_TAURIC_MODEL TR1_PROVIDERS_CONFIG
unset TR1_API_URL TR1_API_TOKEN TR1_API_AUTH TR1_INITIAL_PROMPT
mkdir -p "$TR1_HOME" "$TR1_REPORTS_DIR" "$EXPERIENCE/workspace"
chmod 700 "$EXPERIENCE" "$TR1_HOME" "$TR1_REPORTS_DIR" "$EXPERIENCE/workspace"
cd "$EXPERIENCE/workspace"
trading-r1 sync off
trading-r1 secrets set TAURIC_API_KEY
trading-r1 --profile tauric --mode analytical
```

先执行 `sync off`，再在 **本地交互终端** 的隐藏输入提示中填写密钥。不要把密钥作为命令行参数、写进脚本、贴到聊天或通过管道输入；已经暴露的密钥应撤销并重建。官方 `secrets set` 只在交互终端隐藏输入，密钥文件是本地明文 JSON，而不是加密保险库。

启动后可先问公开、无个人数据的问题，例如：“解释标普500指数和3个月美债收益率的区别，并列出信息来源。”按 `/` 打开命令面板，按 `Ctrl+C` 退出。暂不安装 `daemon`、不创建 `jobs`、不设置邮件或 Telegram 推送。

## 隐私、费用与限制

- 有 Tauric Key 时，会话同步默认开启。官方说明会把问题、模型请求/响应、工具结果复制到 `api.tauric.ai`，因此应在启动前主动关闭。
- **关闭会话同步不等于离线运行**：公开研究问题、工具获取的内容仍会发给所选模型 / 数据服务。不要上传真实持仓、账户流水、密钥或私有数据库内容。
- 模型和数据服务可能按账户套餐或调用计费；Verification 等复核选项会增加时间和 token 消耗，先确认账户额度。
- 本次没有将聊天中的 API Key 保存到本地或用于调用，没有发送模型请求，没有接入 stock-ledger 数据库，没有启动监控或交易。
- 当前只证明包已安装、依赖完整、Windows 启动失败；Linux 界面、密钥有效性、实际研究质量、费用与 A股/ETF 数据覆盖均尚未验证。

## 官方资料

- [项目 README](https://github.com/TauricResearch/Trading-R1)
- [用户手册](https://github.com/TauricResearch/Trading-R1/blob/main/MANUAL.md)
- [官方平台安装检查](https://github.com/TauricResearch/Trading-R1/blob/main/install.sh)
- [官方 PyPI 包](https://pypi.org/project/trading-r1/0.1.2/)
- [Bun 1.4.5 发布与校验文件](https://github.com/oven-sh/bun/releases/tag/bun-v1.4.5)
