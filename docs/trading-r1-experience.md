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
- 用户手动重启后，WSL2 已生效；已安装 Ubuntu 24.04.5 LTS，发行版名称为 `Trading-R1-Ubuntu`，不需要再次重启。
- 已在 Linux 普通用户 `trader` 下安装 Python 3.12.3 独立虚拟环境、`trading-r1==0.1.2` 和 Bun 1.4.5；包哈希、目录权限、POSIX 接口、`pip check`、版本与帮助命令均验证通过。
- 首次启动已安装 108 个 TUI 依赖并成功显示终端界面，analytical 模式和 Tauric 模型选择正常。检查时未保存密钥、未提交研究问题，完成后使用 Ctrl+C 正常退出。
- 测试期间后端只监听 `127.0.0.1:18531`，未安装 Trading-R1 服务或定时任务。不能将 Windows 归档视为可运行的 Linux 客户端。

## 已安装路径

- 独立根目录：`D:\LWH\web\project\trading-r1`，原 `stock-ledger\.tools\trading-r1` 已不存在。
- Windows 旧安装归档：`D:\LWH\web\project\trading-r1\windows-archive`，其中包含 `venv`、`runtime`、`cache`、`install-report.json` 和旧只读诊断脚本。
- 归档不是 Linux 运行时；Windows 虚拟环境的部分入口可能保留旧绝对路径，不能把整体迁移当成重新安装成功。
- WSL 安装包和日志：`D:\LWH\web\project\trading-r1\cache`。
- 独立目录说明：`D:\LWH\web\project\trading-r1\README.md`。
- Ubuntu 虚拟磁盘：`D:\LWH\web\project\trading-r1\wsl\Ubuntu-24.04\ext4.vhdx`。
- Linux 运行时与状态根目录：`/home/trader/.local/share/trading-r1-experience`，位于该虚拟磁盘内；`venv` 为 Python 环境，`bun/bin/bun` 为 Linux Bun，`data` 为状态与密钥，`reports` 为报告，`workspace` 为隔离工作目录。
- Windows 启动入口：`D:\LWH\web\project\trading-r1\start.cmd`；本地密钥输入入口：`D:\LWH\web\project\trading-r1\setup-key.cmd`。
- 未修改 stock-ledger 后端依赖，没有将 Trading-R1 加入系统 PATH；WSL 安装本身会注册微软系统组件。

官方 wheel SHA256：`e70b82a0378792bfc9df8a51122edd9b2f50c4523bd3dfe507ec13197da82da5`。

Bun Windows x64 压缩包 SHA256：`815ab45ec7f549abf87e6869584b506eab088e24225683957b7e150b47d6de30`。

重启后已复查，Ubuntu 在 WSL2 下成功启动。后续可查看状态：

```powershell
wsl --version
wsl --status
wsl --list --verbose
```

## Linux 体验

WSL 是 Linux 运行平台，仍需要 Linux 发行版提供系统库；本机已安装 Ubuntu 24.04 LTS，并将虚拟磁盘放在同级 `trading-r1\wsl` 目录。Linux 安装和状态均独立于 stock-ledger，不复用 Windows 虚拟环境或 Bun。

Linux 用户 `trader` 未授予 sudo 权限，未设置 Linux 登录密码；通过 WSL 启动不需要 Linux 密码。Ubuntu 已成功启动，无需调整 BIOS；没有更改 Windows 启动配置、安全防护或 `.wslconfig`。

先撤销此前贴入聊天的密钥，在 Tauric 账户生成新密钥。双击独立目录的 `setup-key.cmd`，在本地隐藏输入提示中填写；完成后双击 `start.cmd`，也可在 PowerShell 中运行：

```powershell
& 'D:\LWH\web\project\trading-r1\setup-key.cmd'
& 'D:\LWH\web\project\trading-r1\start.cmd'
```

`setup-key.cmd` 仅在配置密钥时运行。启动脚本已验证，它固定使用 Linux 私有目录、端口 18531、Tauric 模型和 analytical 模式，每次启动前关闭会话同步。等价的 Linux 命令如下，不要在代理工具或聊天中填写密钥：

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

## AgentRouter 入口

已在同级 `D:\LWH\web\project\trading-r1` 添加 `setup-agentrouter-key.cmd`、`start-agentrouter.cmd`；原 Tauric 入口保持不变。新入口固定使用 `gpt-6.1-sol` 和 `https://agentrouter.org/v1`，主模型、网页阅读与摘要均通过 Responses，使用独立 Linux `agentrouter` 状态目录、报告、工作目录和端口 `18532`，每次启动关闭同步，不接入股票账本。

AgentRouter Key 仅在本地隐藏输入并存入私有明文文件，不自动复制 Tauric Key。模型调用消耗 AgentRouter 额度，但原版行情、财报等数据工具仍需要另外配置 Tauric 数据服务 Key，使用 `start-agentrouter.cmd --setup-data-key` 在本地输入。配置诊断 `start-agentrouter.cmd --check` 不发起模型请求或显示密钥。

AgentRouter 公开支持客户端列表未列出 Trading-R1，长期大量非编程用途受限；是否允许投研须向平台确认。遇到 `unauthorized_client_error` 不伪装成 Codex 或绕过限制。当前只完成离线配置、协议和本地启动路径验证，尚未验证新 Key、真实推理、费用与投研效果。详情见同级目录 `README.md`。

## 隐私、费用与限制

- 有 Tauric Key 时，会话同步默认开启。官方说明会把问题、模型请求/响应、工具结果复制到 `api.tauric.ai`，因此应在启动前主动关闭。
- **关闭会话同步不等于离线运行**：公开研究问题、工具获取的内容仍会发给所选模型 / 数据服务。不要上传真实持仓、账户流水、密钥或私有数据库内容。
- 模型和数据服务可能按账户套餐或调用计费；Verification 等复核选项会增加时间和 token 消耗，先确认账户额度。
- 本次没有将聊天中的 API Key 保存到本地或用于调用，没有发送模型请求，没有接入 stock-ledger 数据库，没有启动监控或交易。
- 当前已证明 Linux 原版包已安装、依赖完整、CLI 与 TUI 能启动；密钥有效性、实际研究质量、费用与 A股/ETF 数据覆盖仍未验证。

## 官方资料

- [项目 README](https://github.com/TauricResearch/Trading-R1)
- [用户手册](https://github.com/TauricResearch/Trading-R1/blob/main/MANUAL.md)
- [官方平台安装检查](https://github.com/TauricResearch/Trading-R1/blob/main/install.sh)
- [官方 PyPI 包](https://pypi.org/project/trading-r1/0.1.2/)
- [Bun 1.4.5 发布与校验文件](https://github.com/oven-sh/bun/releases/tag/bun-v1.4.5)
