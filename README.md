# B站直播监控助手（Bili Live Monitor）

> 一个装在 Windows 电脑上的「开播提醒小闹钟」：你关注的主播一正式开播，它就用 **Bark** 给你的 iPhone 弹一条通知，点一下直接跳进直播间。

**不需要一直盯着电脑，不需要打开浏览器，不会弹黑窗，也不占任务栏。** 装好之后它安静地缩在屏幕右下角托盘里，开机自动运行。

```
主播开播  ──►  电脑每 30 秒悄悄查一次 B 站公开接口  ──►  iPhone 收到 Bark 推送  ──►  点通知直达直播间
```

## 桌面界面

在「主播管理」里，每位主播都有独立的监控和通知开关。想保留直播记录又不想收到开播提醒时，只需关闭这一行的「通知」。窗口关闭后，监控会在系统托盘继续运行。

![主播管理浅色界面，分列显示监控和通知开关](docs/screenshots/anchors.png)

### 按主播查直播历史

打开「直播历史」左上角的「全部主播」，输入昵称、备注或 UID 的一部分。重名时可以核对右侧的 UID。用 ↑ / ↓ 移动，按 Enter 确认，按 Esc 保留原来的筛选。勾号标记当前已选的主播。还可以按日期缩小范围，再导出 CSV。

| 展开主播列表 | 输入关键词后 |
| --- | --- |
| ![昵称与 UID 分列，勾号标记当前主播](docs/screenshots/history.png) | ![输入北字后只显示匹配的主播](docs/screenshots/history-search.png) |

<details>
<summary>查看开关、分类标签与搜索框的交互动图</summary>

开关可以在滑动途中再次切换。切换分类时，下划线跟随当前标签移动。输入搜索词后，右侧会出现清除按钮。关闭 Windows 动画效果后，这些控件会直接显示最终状态。

![主播管理和程序设置的浅色与深色交互演示](docs/screenshots/interactions.gif)

</details>

<details>
<summary>查看更多截图和桌面快捷键</summary>

![监控概览与在播名单](docs/screenshots/overview.png)

| 推送记录 · 深色 | 程序设置 · 深色 |
| --- | --- |
| ![查看每次推送的结果与重试次数](docs/screenshots/notifications.png) | ![调整检测间隔和通知选项](docs/screenshots/settings.png) |

| 范围 | 快捷键 |
| --- | --- |
| 主窗口 | Ctrl+1 至 Ctrl+5 切换页面，Ctrl+B 折叠导航，F5 立即检测 |
| 主播管理 | Ctrl+F 搜索，Ctrl+N 添加，Enter 打开直播间，F2 修改备注，Alt+↑ / ↓ 排序 |

</details>

截图和动图均使用临时示例数据。在项目目录运行 `.venv\Scripts\pythonw.exe -m app.qt_demo` 可离线体验。运行 `scripts\open_gui.bat` 打开正式界面。旧版升级到 PySide6 时，先运行 `.venv\Scripts\python.exe -m pip install -r requirements.txt`，再从托盘重启程序。

### 它适合谁

- 想第一时间知道某几位 B 站主播开播，但不想一直开着网页/插件的人
- 只有 iPhone、希望收到手机系统弹窗提醒的人（配合免费的 Bark App）
- 希望程序长期挂在后台、省电省内存、不折腾的人

### 几个让人安心的特点

| 特点 | 对新手意味着什么 |
|---|---|
| 只查公开接口 | 不用登录 B 站账号，不模拟浏览器、不截图、不爬页面 |
| 同一场只提醒一次 | 不会每隔 30 秒叮咚一次；网络抽风也不会误报「下播了又开播」 |
| 轮播不算开播 | 挂着录播/轮播循环时不会打扰你 |
| 静默后台 | 用 `pythonw.exe` 运行，没有命令行黑窗口；关掉界面只是收进托盘，监控继续 |
| 密钥不落盘明文 | Bark 密钥存在 **Windows 凭据管理器** 里，配置文件和日志里看不到 |
| 后台运行 | 关闭窗口后继续在托盘监控，实际资源占用随设备和名单规模变化 |

---

## 零门槛：发给 Agent 一键部署（推荐）

如果你在用 AI 编程助手 / 电脑 Agent（如 WorkBuddy、Claude Code、Cursor、Codex 等），**完全不用自己动手装环境、敲命令**：

1. 先想好三件事（也可以先留空，装完在界面里点鼠标补填）：
   - **安装位置**：默认建议 `D:\BiliLiveMonitor`（纯英文路径）；
   - **Bark 设备密钥**：iPhone 装好 Bark App 后首页那串字符（想稍后自己在界面粘贴也行）；
   - **想监控的主播**：UID、个人空间链接或直播间链接，一行一个（想稍后自己添加也行）。
2. 把下面**整个代码框里的文字**复制下来，连同你的密钥/主播清单一起发给你的 Agent 即可：

````text
请帮我在当前 Windows 10/11 电脑上自动部署「B站直播监控助手」（开源仓库：https://github.com/Tsingyun/bili-live-monitor）。全程由你直接执行命令完成，不要只给我教程。遇到问题先自行排查解决，最后再用大白话向我汇报结果。

【用户参数】
- 安装目录：<可选，默认 D:\BiliLiveMonitor>
- Bark 设备密钥：<可选，在此粘贴；没有就先留空，并提醒我之后在程序设置里添加>
- 主播清单（UID / 直播间号 / space.bilibili.com 或 live.bilibili.com 链接）：<可选，一行一个；没有就先留空>

【执行步骤与硬性要求】
1. 环境检查：确认是 Windows 10/11，运行 `python --version`（不行再试 `py -3 --version`）确认有 Python 3.10 及以上。若没装 Python，告诉我去 https://www.python.org/downloads/ 安装并勾选 "Add python.exe to PATH"，装好后再继续。确认 git 可用。
2. 拉取代码：若目标目录还不是本仓库，执行 `git clone https://github.com/Tsingyun/bili-live-monitor.git "<安装目录>"`；若已存在 `.git` 且工作区干净，可 `git -C "<安装目录>" pull --ff-only`。不要删除已有的 `data\`、`config.json` 或 `logs\`。
3. 创建虚拟环境并装依赖（在 `<安装目录>` 下执行）：
   - 若 `.venv\Scripts\python.exe` 不存在：`python -m venv .venv`
   - `.venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple`
4. 正式安装并启动后台（用非交互命令，不要直接跑 `scripts\install.bat`，因为它末尾有 pause 会卡住等待按键）：
   - 在 `<安装目录>` 执行 `.venv\Scripts\python.exe -X utf8 manage.py install`
   - 它会自动创建桌面快捷方式「B站直播监控助手」、开始菜单项、注册登录自启任务，并以 `pythonw.exe` 无黑窗方式启动后台监控（管理窗口默认收在托盘，不弹窗打扰）。
5. 写入 Bark 密钥（仅当用户给了密钥时执行；全程保密）：
   - 在 `<安装目录>` 下用 `.venv\Scripts\python.exe -X utf8` 运行下面这段 Python（密钥通过子进程环境变量 BLM_NEW_KEY 传入，不要硬编码进落盘脚本文件）：
     ```python
     import os, sys
     root = r"<安装目录>"
     sys.path.insert(0, root)
     from app.paths import ensure_dirs
     from app.security import SecretStore
     paths = ensure_dirs(root)
     store = SecretStore(paths["data_dir"])
     store.add_key(os.environ["BLM_NEW_KEY"])
     print("密钥后端:", store.backend, "| 已保存密钥数量:", len(store.get_keys()))
     ```
   - 铁律：不要把完整 Bark 密钥打印到终端输出、写进日志、写进 `config.json` 或任何会提交到 git 的文件里；不要把密钥提交进仓库。用完删除临时脚本文件。
6. 批量添加主播（仅当用户给了主播清单时执行；离线直写本地数据库，不另起监控线程）：
   - 在 `<安装目录>` 用 `.venv\Scripts\python.exe -X utf8` 运行下面这段 Python：
     ```python
     import sys
     root = r"<安装目录>"
     sys.path.insert(0, root)
     from app.paths import ensure_dirs
     from app.db import Database
     from app.config import ConfigManager
     from app.security import SecretStore
     from app.monitor import MonitorEngine
     paths = ensure_dirs(root)
     db = Database(paths["db_path"])
     cfg = ConfigManager(paths["config_path"])
     secrets = SecretStore(paths["data_dir"])
     engine = MonitorEngine(db, cfg, secrets, avatar_dir=paths["avatar_dir"])  # 注意：不要调用 start_background()
     for item in ["<主播1>", "<主播2>"]:
         ok, msg = engine.add_anchor_by_input(item)
         print(ok, msg)
     engine.bili.close()
     db.close()
     ```
   - 若后台进程已经在运行，它会按下一轮周期自动读到新主播，无需重启；添加结果逐条记录稍后汇报给我。
7. 验收检查（全部执行并把关键结果告诉我）：
   - `.venv\Scripts\python.exe -X utf8 manage.py status`：确认「登录自启任务: 已开启」「后台进程: 运行中」「Bark 已配置密钥」（若配置了密钥应为 True）。
   - `.venv\Scripts\python.exe -X utf8 manage.py diag`：确认能正常返回 JSON（包含 monitor / http / db / push / threads 等诊断字段），记录 `tick_status` 与数据库提交耗时。
   - 确认没有弹出常驻黑窗口，桌面已出现「B站直播监控助手」快捷方式。
8. 最后用通俗中文向我汇报：安装目录、自启是否开启、后台是否运行、密钥保存数量（不要显示完整密钥）、每个主播添加是否成功，并提示我双击桌面「B站直播监控助手」→ 程序设置 → 点「发送测试通知」验证手机能收到 Bark 推送。
````

> 小提示：密钥只存在你自己电脑的 Windows 凭据管理器里（或 DPAPI 加密文件兜底），Agent 也不会把它写进任何代码或上传。

---

## 一、三步开始用（全程照着点就行）

### 第 1 步：安装（约 2 分钟）

1. 确认电脑装了 **Python 3.10 或以上**。没有的话去 [python.org/downloads](https://www.python.org/downloads/) 下载安装，**安装第一屏记得勾选 `Add python.exe to PATH`**。
2. 下载本项目的 ZIP（点页面右上角 `Code` → `Download ZIP`），或用 `git clone https://github.com/Tsingyun/bili-live-monitor.git` 拉取，放到一个**纯英文路径**的文件夹，例如 `D:\BiliLiveMonitor`。
3. 双击打开文件夹里的 **`scripts\install.bat`**，等它自动装好依赖、创建桌面图标、打开开机自启并启动后台。看到 `Setup finished` 就成功了。

> 安装成功后，桌面会出现 **`B站直播监控助手`** 图标，开始菜单里也会有 `B站直播监控助手` 文件夹（含「打开管理界面」「停止监控」「卸载助手」）。以后日常操作**双击桌面图标即可，不用再跑安装脚本**。

### 第 2 步：在 iPhone 上装 Bark，拿到「设备密钥」

Bark 是一个免费的 iPhone 推送 App，本程序靠它把消息送到你手机上。

1. 在 iPhone 的 App Store 搜索并下载 **Bark**。
2. 打开 Bark，首页会显示一串 **设备密钥（Device Key）**，长得像 `aBc123...` 这样的一小段字符。点它旁边的复制按钮。
   - 如果你用的是自建 Bark 服务器，把服务器地址也记下来；用官方的话保持默认 `https://api.day.app` 就好。
3. 回到电脑，双击桌面的 **`B站直播监控助手`** 打开管理界面 → 点左侧 **「程序设置」**：
   - 在「Bark 服务器」确认或填写地址；
   - 在「设备密钥」处粘贴刚才复制的密钥并点添加（支持添加多个密钥，多台 iPhone/iPad 都能收到）；
   - 点 **「发送测试通知」**。手机弹出 `B站直播监控助手 · 测试通知` 就说明接通啦！

> 密钥只会存进 Windows 凭据管理器，界面上也只显示脱敏后的样子（例如 `aBc****xyz`），不用担心被人看到。

### 第 3 步：添加你想盯的主播

1. 管理界面点左侧 **「主播管理」**，在输入框粘贴下面**任意一种**信息，点「添加」：

   | 方式 | 例子 |
   |---|---|
   | 个人空间链接（最推荐，直接复制浏览器地址栏） | `https://space.bilibili.com/123456` |
   | 直播间链接 | `https://live.bilibili.com/654321` |
   | 纯 UID（空间链接里 `/space.bilibili.com/` 后面的数字） | `123456` |
   | 纯直播间号 | `654321` |

   **UID 在哪找？** 打开主播的 B 站个人主页，浏览器地址栏 `space.bilibili.com/` 后面那串数字就是。
2. 程序会自动填好昵称、头像和真实房间号，不需要你手动查。
3. 列表里每个主播都可以单独「开关监控」「开关开播通知」「调整顺序」或「删除」。

> **小提示**：添加时如果对方**正好正在直播**，默认不会立刻给你推送（免得一加进去就叮一下），等他下次开播就会正常提醒。想改这个行为，可以在「程序设置」里勾选「首次添加在播也通知」。

---

## 二、以后每天怎么用它

日常**完全不用打开管理界面**，看右下角托盘里的状态声波图标就够了：

| 托盘图标颜色 | 含义 |
|---|---|
| 🟢 绿色 | 一切正常，正在监控 |
| 🟡 黄色 | 部分请求失败，正在自动重试 |
| 🔴 红色 | 网络或接口持续异常（恢复后会自动变绿） |
| ⚪ 灰色 | 你手动点了「暂停监控」 |

- **鼠标悬停**在图标上：能看到当前状态、监控几位主播、几位正在直播、最近一次检测时间。
- **左键双击**图标 或 **双击桌面快捷方式**：打开管理界面（已经在运行就直接唤出原窗口，不会多开）。
- **右键图标**：`打开界面`、`立即检测一次`、`测试推送`、`暂停/恢复监控`、`查看日志`、`重启程序`、`退出`。
- **点界面右上角的 ×**：只是把窗口收进托盘，**监控仍在继续**，也不会在任务栏留窗口。想彻底停止，请右键托盘图标点「退出」，或用开始菜单里的「停止监控」。

---

## 三、五个页面分别是干嘛的

| 页面 | 用途 |
|---|---|
| **监控概览** | 一眼看当前健康状态、监控人数、正在直播的主播、最近检测与推送情况 |
| **主播管理** | 添加/编辑/删除主播，单独开关监控和通知，调整顺序，搜索筛选 |
| **直播历史** | 按昵称、备注或 UID 选择主播，按日期查看场次、时长和推送状态，可导出 CSV |
| **推送记录** | 查看每条通知成功/失败与原因；漏收了可以点「重发」 |
| **程序设置** | 配 Bark 密钥、检测间隔、铃声/级别/分组、自启开关、深浅色主题、导入导出配置 |

几个新手常用的设置建议：

- **检测间隔**：默认 `30` 秒，够快也够省。想更省电可以调到 60 秒。
- **通知级别**：默认 `active`；如果 iPhone 开了专注模式怕漏提醒，改成 `timeSensitive`（可穿透专注模式）。
- **下播通知 / 标题变更通知 / 故障提醒**：默认都关着，避免太吵；需要再按需打开。
- **深/浅色主题**：可选「跟随系统 / 浅色 / 深色」。
- **界面与窗口**：使用 PySide6 和 Windows 原生窗口，支持拖动缩放、最大化、浅色与深色主题。关闭窗口会隐藏到托盘，监控继续。随附 HarmonyOS Sans SC 和 JetBrains Mono 字体。
- **配置导入导出**：普通配置导出不含 Bark 密钥；完整备份可包含明文密钥，请妥善保管。

---

## 四、常见问题（先看这里）

**Q：手机没收到开播通知？**
按顺序检查：
1. 右下角托盘图标是不是绿色（灰色代表暂停了，右键点「恢复监控」）；
2. 「程序设置」里 Bark 密钥是否配置了，点「发送测试通知」看手机弹不弹；
3. 手机 Bark 的「通知」权限是否打开、有没有开专注模式屏蔽（可把通知级别改成 `timeSensitive`）；
4. 「主播管理」里这位主播的「开播通知」开关是否打开；
5. 去「推送记录」页看那条记录是成功还是失败，失败的话看原因或点「重发」。

**Q：为什么轮播的时候不提醒我？**
B 站把「直播中」和「轮播（循环播放录播）」分成两种状态。本程序只在**正式直播**时提醒，轮播不算开播，这是刻意的，避免被回放反复打扰。

**Q：同一场直播会反复收到通知吗？**
不会。程序把每场直播的开播场次和推送记录存在本地 SQLite 数据库里，同一场只推一次；就算中途重启程序、网络断一下，也不会重复推。

**Q：电脑关机/休眠那段时间主播开播了，开机后会补发吗？**
如果重启后主播**还在播**，且开播时间在补发窗口内（默认 120 分钟），会补发一条；如果已经下播了，就不会拿历史场次来打扰你。

**Q：电脑重启后需要手动打开吗？**
不需要。安装时已开启「登录自启」，登录后会自动无窗口运行。可以在「程序设置」里随时开关这个选项。

**Q：右下角找不到托盘图标？**
Windows 有时会把不常用图标折叠进托盘的 `^` 箭头里，点开找找状态声波图标；也可以直接双击桌面 **`B站直播监控助手`** 图标打开界面。托盘图标由后台进程提供，只要后台在运行就会显示。

**Q：会不会要我登录 B 站账号 / 上传我的主播列表？**
不会。只调用 B 站公开的状态接口，不需要账号密码，不上传你的主播列表、密钥或历史记录，所有数据只保存在本机安装目录下。

**Q：想换电脑或重装系统，怎么保留记录？**
把安装目录里的 `config.json` 和 `data\` 文件夹拷到新电脑，重新在「程序设置」里填一次 Bark 密钥即可（密钥出于安全考虑不会随文件明文导出）。

**Q：怎么卸载？**
点开始菜单 → `B站直播监控助手` → **`卸载助手`**（或双击 `scripts\uninstall.bat`）。窗口里可以选「保留配置、直播历史与日志」或「彻底删除全部数据」，程序会同时清理自启任务、后台进程和快捷方式。若想连 Windows 凭据管理器里的密钥也清掉，在「控制面板 → 凭据管理器 → Windows 凭据」中删除 `BiliLiveMonitor/BarkKeys` 即可。

---

## 五、进阶：维护命令与目录说明

**日常不需要用命令行**，下面只是给喜欢敲命令的朋友准备的速查（在程序目录下执行）：

```bat
.venv\Scripts\python.exe manage.py status     :: 查看运行状态、自启与最近检测
.venv\Scripts\python.exe manage.py diag       :: 输出监控/HTTP/数据库/推送/GUI 内部诊断 JSON（只读）
.venv\Scripts\python.exe manage.py start      :: 无窗口启动后台
.venv\Scripts\python.exe manage.py stop       :: 优雅停止后台
.venv\Scripts\python.exe manage.py restart    :: 无窗口重启
.venv\Scripts\python.exe manage.py install    :: 重建快捷方式 + 自启 + 启动
```

目录结构：

```
BiliLiveMonitor\
├── scripts\              # 新手一键脚本：安装 / 打开界面 / 停止 / 卸载
├── app\                  # 监控引擎、数据存储、托盘、PySide6 界面等源码
├── assets\fonts\         # 随附字体：HarmonyOS Sans SC、JetBrains Mono（含各自许可协议全文）
├── data\                 # SQLite 数据库、头像缓存等（请勿手动删除）
├── logs\                 # 运行日志，按天轮转，默认保留 14 天
├── config.json           # 配置（不含密钥明文）
├── manage.py             # 维护入口
├── uninstall_gui.py      # 图形化卸载向导
└── requirements.txt      # Python 依赖清单
```

> **字体许可声明**：本软件随附并使用了 **HarmonyOS Sans Fonts**（HarmonyOS Sans SC，版权所有 Copyright 2021 Huawei Device Co., Ltd.）。字体文件依据 HarmonyOS Sans Fonts License Agreement 以未修改原样随本软件捆绑分发（许可全文见 `assets/fonts/LICENSE-HarmonyOS-Sans.txt`）；等宽字体 JetBrains Mono 按 SIL Open Font License 1.1 授权（`assets/fonts/OFL-JetBrainsMono.txt`）。

**更新版本但保留数据**：只替换 `app\`、`manage.py`、`uninstall_gui.py`、`scripts\` 等代码文件，**不要覆盖 `data\` 和 `config.json`**，然后右键托盘图标点「重启程序」即可。依赖有变化时执行 `.venv\Scripts\python.exe -m pip install -r requirements.txt`。

---

## 六、技术说明与隐私

- **接口**：只请求 B 站公开的直播状态接口与 Bark 推送接口，无浏览器自动化、无付费 AI、无本地网页管理后台。批量接口若偶发 `412` 风控，会自动冷却并无缝切换到免登录降级接口，监控与轮播判断照常准确。
- **本地控制**：管理窗口与监控引擎在同一进程中运行。本地控制接口仅监听 `127.0.0.1`（端口 18573–18592 自动选择），并校验随机 Token。
- **密钥保护**：优先存 Windows 凭据管理器（目标 `BiliLiveMonitor/BarkKeys`），文件兜底使用系统 DPAPI 加密；日志会自动把密钥打码成 `***`。
- **稳定性**：全局单实例互斥、登录自启与异常自动拉起、休眠唤醒后自动续检、网络异常指数退避、配置损坏自动备份恢复、分级心跳看门狗（暂停时不干预；单轮超时只观察、不杀线程、不并发重查；线程意外退出安全重启且有每小时频率上限）。
- **性能与资源优化（近期专项升级）**：
  - **监控引擎**：单轮检测中的心跳、主播状态与元数据合并为**一次 SQLite 事务提交**（开启 WAL），减少写盘锁竞争；提供完整生命周期指标（最近开始/完成/成功时间、当前耗时、单轮均值/峰值、跳过重叠次数）。
  - **网络层**：非主线程使用 `threading.local()` 线程局部 `requests.Session` 复用连接且互不干扰，保留批量查询、`412` 风控熔断与免登录接口降级，并记录请求次数与平均/最大延迟。
  - **头像与界面流畅度**：头像使用后台线程池缓存并去重；主播列表按可见行绘制，历史和推送记录按页读取，窗口缩放时实时更新布局。
  - **内部诊断**：运行 `.venv\Scripts\python.exe manage.py diag` 可随时只读查看监控线程、HTTP 延迟、数据库锁等待与提交耗时、推送队列积压与成功率、线程存活、头像任务以及界面刷新耗时/任务积压等 JSON 指标（不堆在主界面上，也不干扰监控）。

## 七、开发者：运行验收测试

```bat
:: 可选：设置真实 Bark 测试密钥，用于第 3 项真实推送验收（不设置则该项会提示缺失）
set BLM_TEST_BARK_KEY=你的设备密钥
.venv\Scripts\python.exe -X utf8 tests\run_tests.py
```

15 项测试覆盖真实 B 站接口与真实 Bark 推送、分批隔离与 412 熔断降级、开播触发与防重、停机补发、断网退避、推送重试、托盘与 GUI、登录自启、无黑窗、配置恢复、暂停/重启/卸载与资源占用。详细结果写入 `tests/test_report.json`（该文件不入库）。测试全部使用独立临时目录与测试凭据，不会改动正式数据，也不会向正式密钥推送。

另外还有一组**纯本地、不发真实推送、不动鼠标**的性能与稳定性单元测试（16 项），随时可以跑：

```bat
.venv\Scripts\python.exe -m unittest tests.test_perf_stability -v
```

覆盖数据库事务合并与锁统计、看门狗超时只观察不并发/不杀线程与恢复后继续检测、暂停不干预、HTTP 多线程 Session 隔离、主播列表行复用与搜索隐藏、历史页心跳过滤、界面消息队列预算分片与同标签合并等。

PySide6 界面及场次修复的回归测试可运行：

```bat
.venv\Scripts\python.exe -m unittest tests.test_review tests.test_qt_anchors tests.test_qt_gui -v
```
