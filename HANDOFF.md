# HANDOFF · 接手必读

> 这份文档是给**下一个接手的人或 AI** 看的，不是给客户看的。
> `README.md` 讲「这是什么、怎么用」；本文讲「现在到哪一步了、哪里是坏的、改哪里、改完必须验什么」。
> 所有结论都来自实测，不是推测。写本文时间点：**2026-12-12 17:00 / v1.0.4**。

---

## 0. 先看这 30 秒

| 问题 | 答案 |
|---|---|
| 现在什么版本 | `1.0.8`（`app/branding.py` 的 `VERSION`） |
| 发到哪了 | GitHub Release `v1.0.8`，两个资产：`zip`（绿色包/在线更新）+ `Setup.exe`（客户安装用） |
| 能用吗 | 本机端到端测试通过；客户机已实测两台，报错均已修（剪贴板见 ISSUE-11、人工动鼠标见 ISSUE-13/14） |
| 有已知坏点吗 | 详见 [§7 问题台账](#7-问题台账)：已修 4 条（ISSUE-11/12/13/14），未修 10 条，其中 1 条 P0（条件触发会静默闪退），5 条 P1 |
| 下一版怎么发 | 见 [§10 构建与发布](#10-构建--测试--发布)，4 条命令 |
| 最不该动的地方 | 见 [§12 改动守则](#12-改动守则红线)，有 6 条红线 |

**接手第一件事**：不要急着改代码。先跑 §9 的排障流程把现场日志拿到，因为 90% 的"客户机不行"最后都定位到三类：弹窗遮挡、设备/方案没加载完、账户权限。这三类里有两类不用改代码。

**关于输入方式**（最容易踩的坑）：账号密码首选剪贴板，但客户机上剪贴板可能被远控/贴板工具占着。降级链已实现并实测：剪贴板 → 真实按键（`type_keys`）→ `WM_CHAR`。**不要用 `SendInput + KEYEVENTF_UNICODE`，Qt 完全不认**，详见 ISSUE-11。

**关于鼠标**：`mouse_event` 的 down/up 点在**当时的光标位置**，不是我们想点的点。所以任何点击都必须走 `hid.click`（内含落点回读校验），**不要直接调 `win32api.mouse_event`**。任何用缓存 `rect` 算坐标的地方，动手前必须过 `login._live_rect()`。详见 ISSUE-13。

---

## 1. 这是什么

把萤石云客户端（`ESEzvizClient.exe` 2.9.2.64177）每天的重复操作自动化：

```
开机 ──8s──▶ 提示条出现 ──▶ 等桌面就绪 ──▶ 拉起客户端 ──▶ 登录
   ──▶ 工作台点「视频监控」──▶ 刷设备列表 ──▶ 开轮巡 ──▶ 全屏四宫格
```

替代原来的按键精灵（`.q` + 大漠插件）方案。全程视觉判定（OpenCV 模板匹配）+ SendInput 注入，**不读控件树**——客户端是 Qt WebEngine 自绘，UIA / `WM_GETTEXT` 全拿不到，这是所有设计选择的起点。

---

## 2. 当前状态快照

| 项 | 值 |
|---|---|
| 仓库 | `https://github.com/RunWang925/ezviz-assist`（**public**，客户机匿名下载更新用） |
| 最后提交 | `f3426a0` fix(input): 客户机剪贴板被占用时账号密码填不进去 |
| Python | `C:/Users/Zoe/.workbuddy/binaries/python/versions/3.13.12/python.exe`（固定，**无 tkinter**） |
| 本机安装位置 | `C:\Program Files\ESEzvizAssist`（已装 1.0.5，自检全过） |
| 测试覆盖 | `tools/test_setup.py` 端到端装/卸 19 项；`tools/test_clip.py` 三层输入兜底单测；`tools/test_typing.py` 真客户端登录框逐种输入方式验证；`tools/test_login_noclip.py` 强制剪贴板全断跑完整登录段；`tools/stress_login.py` 连续登录压测（跑过 21 轮） |
| 客户机状态 | 第一台实测暴露「剪贴板不可用」，1.0.5 已修，待客户重新安装验证 |
| 已知限制 | Win7/Win8 不支持（Python 3.13 要求 Win10+），安装器会拦下；GitHub 直连 33KB/s，更新靠加速站 |

---

## 3. 硬约束（改代码前必须接受的前提）

违反任何一条，整套视觉判定会失效，且失效方式是**静默错位**（点到别的地方），比报错难查得多。

1. **分辨率 1920×1080 / DPI 100%**。所有模板和像素框都在这个基准上标定。
2. **客户端版本 2.9.2.64177**。界面元素位置绑死这个版本，升版要重新标定模板。
3. **客户端不可自动化升级**。界面一升级，模板全废。
4. **Qt WebEngine 只认剪贴板粘贴**。模拟 `V` 键必须带扫描码（`MapVirtualKey(0x56)`），否则字符翻倍。
5. **轮巡运行中整个界面被压暗**。此时模板匹配全部失效，不能再做任何视觉判断。
6. **设备列表为空时，左下角轮巡图标会整个消失**。页面判定必须同时认顶部「视频监控」标签。
7. **Qt 左栏是固定像素布局**。窗口放大时控件不跟着缩放，搜索区必须用像素框，比例框只能当兜底。
8. **密码用 DPAPI 加密**，绑定「这台机器 + 这个 Windows 用户」。**换机必须重填**，`config.json` 不能跨机拷。
9. **日志和配置写在 exe 同目录**（`C:\Program Files\...`），不是 `_internal`，也不是 `%APPDATA%`。
10. `config.json` 的 `password_enc` 一旦解不开，程序认为没密码 → 弹设置窗口。

---

## 4. 代码地图

按「改它的风险」排序，风险高的放前面。

| 文件 | 行数 | 职责 | 关键入口 | 改动风险 |
|---|---|---|---|---|
| `app/navigate.py` | 574 | 页面导航、设备列表刷新、页面状态判定 | `enter_video_page()` `ensure_devices_loaded()` `page_state()` | **高**（判据多，互相牵制） |
| `app/patrol.py` | 406 | 轮巡对话框：方案加载/重试/选方案/开始/全屏 | `run()` `ensure_plans_ready()` `detect_state()` | **高**（全是比例坐标） |
| `app/login.py` | 458 | 登录段，网络异常 vs 账号异常分类重试 | `login()` `_wait_login_result()` `network_ok()` | **高**（像素阈值标定过） |
| `app/update.py` | 691 | 在线更新：清单→下载→校验→覆盖→重启 | `run_update()` `download()` `build_mirrors()` | 中 |
| `app/winui.py` | 367 | 极简 Win32 控件封装（纯 ctypes，零依赖） | `Win32Window` | 中（`WS_GROUP` 等常量易错） |
| `app/toast.py` | 358 | 右下角提示条（独立线程、点击穿透、错误态常驻） | `Toast.set()` | 低 |
| `app/ui_setup.py` | 308 | 设置窗口（账号/方案/延迟/检查更新） | `SetupDialog` | 低 |
| `app/winapi.py` | 210 | 窗口枚举/查找/前台切换/WMI 启动 | `find_main_window()` `focus_window()` | **高**（窗口判据一改全线崩） |
| `app/launcher.py` | 191 | 桌面就绪检测、客户端启动与查重 | `ensure_client()` `wait_client_ui()` | 中 |
| `app/vision.py` | 163 | 抓屏 + 模板匹配 + 颜色统计 | `match_one()` `find_white_panel()` | 中（阈值都在调用方） |
| `app/config.py` | 185 | 配置读写 + DPAPI | `Config` `DEFAULT` | 低 |
| `app/inputlock.py` | **执行期间只锁鼠标**（仅 `WH_MOUSE_LL`，键盘一概不碰）。改锁定逻辑必看 ISSUE-13/14 |
| `app/hid.py` | 171 | 键鼠注入 + `release_all()` | — | **高**（漏放键会让整机失去输入） |
| `app/autostart.py` | 113 | 自启自检与自愈 | `check()` `ensure()` | 中 |
| `app/esc.py` | 102 | ESC 全局监听，`sleep` 可中断 | `EscMonitor` | 低 |
| `main.py` | 537 | 入口：模式判定、流程编排、错误收尾、自检、卸载 | `main()` `run_flow()` `selftest()` `uninstall_flow()` | 中 |
| `installer/core.py` | 826 | 安装核心：解压/快捷方式/计划任务/卸载登记 | `install_all()` `enable_autostart()` `autostart_state()` | **高**（计划任务踩过大坑） |
| `installer/setup.py` | 426 | 安装器 UI + 静默模式 | `SetupApp` `silent_install()` | 中 |

辅助脚本（`tools/`，都不是运行时代码，可随便改）：

| 脚本 | 用途 |
|---|---|
| `postbuild.py` | 打包后处理：剔 pythonwin / 剔 opencv ffmpeg / 依赖体检（缺失直接让打包失败） |
| `pack_release.py` | 打发布 zip + 生成 `version.json` |
| `make_setup.py` | 把 `dist/ESEzvizAssist` 打成单文件 `Setup.exe` |
| `publish_release.py` | 用 GCM 凭据发 GitHub Release（无需 PAT） |
| `test_setup.py` | 端到端装→验→卸→验干净，19 项断言 |
| `stress_login.py` | 连续登录压测（`--rounds N --no-video`） |
| `calib_login.py` / `calib_pwd.py` | 重新标定登录框像素坐标/阈值 |
| `gen_task_xml.py` | 生成正确的计划任务 XML（现场救急用） |
| `check_deps.py` | 手写 PE 导入表解析，扫 DLL 依赖 |
| `make_icon.py` / `make_example_config.py` | 图标 / 干净配置 |

---

## 5. 全链路时序与时间预算

**注意**：没有任何一处用"固定 sleep 等加载"。全部是「轮询判定 + 上限」，状态一变立刻往下走。只有两处刻意固定等待，原因见备注。

| 阶段 | 判定依据 | 轮询 | 上限 | 超时行为 | 配置键 |
|---|---|---|---|---|---|
| 等桌面就绪 | 任务栏窗口 + 分辨率≥1024×720 + 键鼠空闲≥1.5s | 0.5s | 45s | 仅 warning，强行继续 | `ready_timeout` `ready_poll_ms` `input_idle_ms` |
| 拉起客户端 | 进程存在→接管；进程起→等窗口 | 0.4~0.6s | 进程 15s / 窗口 90s | 进程在但 60s 无窗口→判僵尸→杀重启；90s 报 `LaunchError` | `launch_timeout` |
| 等登录窗 | `Qt5QWindow` + 尺寸 260~420×420~600 + 进程名 | 0.5s | 60s | 报 `TimeoutError` | `login_timeout` |
| 切账号密码页 | 点 tab 后重取窗口（窗口会变高） | **固定 0.6s** | — | 备注：必须等窗口增高，否则后续坐标全偏 | — |
| 填账号密码 | 像素复核 `<215` 计数 `≥80` 算有内容；每次动手前 `_live_rect` 重读窗口矩形 | — | 单格 2 次（+ 点不中再 3 次） | 两次都空 → 报「剪贴板被占用或未接受键盘输入」 | `PIX_THR` `PIX_MIN_TEXT`（常量）、`lock_input` |
| 点登录等结果 | 主窗出现 **或** 登录窗消失（关窗后 +0.8s） | 0.4s | 12s | 存现场截图 → 分类重试 | **硬编码 12.0**（见 ISSUE-07） |
| 点任意控件 | `_place()` 回读光标，容差 6px×3 次，放不住就不按 | 20/60ms | 3 次 | 返回 False → 上层当"没点"重试；计数进日志 | — |
| 登录失败分类 | DNS + TCP:443 多 host 探测（整体 4s 封顶） | — | — | 网络不通 → 5/8/12/15/20/25 六次共 85s；网络通 → 重填 1 次，仍失败 `LoginRejected` | `login_net_retry_delays` |
| 进视频监控页 | `page_state()` 四态；卡片 0.35s 一轮最多 3s | 0.35/0.6s | 3 轮 ×(3s+15s) | 报 `PageError`「没找到入口」 | `page_timeout` |
| 刷设备列表 | 空态占位图标 + 设备区内容占比 ≥0.65 | 0.35s | 150 次 / 900s | 报 `PageError`「一直是组织下无设备」 | `device_refresh_*` `device_fill_min` |
| 等轮巡对话框 | 白面板 bbox 出现（≥85% 在主窗内） | 0.5s | 30s | 报 `PatrolError` | — |
| 方案加载中 | `detect_state()=="loading"`（不点击，纯等） | 1.2s | 95s | 报「一直转圈」（文案不准，见 ISSUE-04） | `plan_load_timeout` |
| 方案加载失败 | `retry_fail.png` 命中 → 点「点击重试」 | 1.5~3s | 200 次 / 600s | 报「已点 N 次未恢复」；连续 15 次→关窗等 3s 重开 | `retry_*` |
| 点开始轮巡 | 对话框是否关闭 | 0.4s | 3 次 | 每次失败重选方案+复勾后重点 | — |
| 切全屏 | 窗口尺寸变大 15% 以上 | **固定 3.0s** 起 | 3 次 | 仅 warning，**不中断**（轮巡已在跑） | `auto_fullscreen` |

**ESC 全程可打断**：所有 `sleep` 都是 `esc.sleep()`，按键→停止实测 36ms。包括 85 秒网络重试、900 秒设备刷新预算里。

---

## 6. 视觉判据登记表

所有阈值都是在 **1920×1080 / DPI100 / 客户端 2.9.2.64177** 上实测标定的。改之前先看「实测分离度」这一列——分离度小的，说明余量小，别乱调。

### 模板文件（`tpl/`）

| 模板 | 用途 | 阈值 | 实测分离度 | 失效条件 |
|---|---|---|---|---|
| `patrol_icon.png` | 视频监控页左下角「轮巡」图标 | 0.80 | — | **设备为空时消失**；轮巡运行中消失 |
| `patrol_running.png` | 轮巡中「⇢下一组/‖暂停/■结束」那一行 | 0.75 | — | 只在左下角 35%×12% 区域搜，防误判 |
| `video_tab.png` | 顶部「视频监控 ✕」标签页 | 0.85 | — | 只在顶部条搜；错误页时也没有 |
| `video_card.png` | 工作台上的「视频监控」卡片图标 | 0.80 | — | 错误页/弹窗遮挡时匹配不到 |
| `refresh_btn.png` | 左栏「铺满」右边刷新小按钮 | 0.80 | 未命中时用固定偏移兜底 | 左栏布局变化 |
| `no_device.png` | 「组织下无设备」占位图标 | 0.80 | 自身 1.0000 / 整屏次高 0.2797 | — |
| `reload_btn.png` | 错误页「重新加载」按钮 | 0.85 | 错误态 1.0000 / 正常页 0 | 错误页文案改版 |
| `retry_fail.png` | 「方案加载失败, 点击重试」 | 0.80 | 故障 1.0000 / 正常 0.4898 | — |
| ~~`dlg_title.png`~~ | **已废弃，代码里 0 处引用** | — | — | 可删（见 ISSUE-09） |

### 数值判据（非模板）

| 判据 | 值 | 位置 | 实测数据 |
|---|---|---|---|
| 登录框「有文字」 | `min(RGB) < 215` 的像素 `≥ 80` | `login.PIX_THR` / `PIX_MIN_TEXT` | 空框 20/0；已填聚焦 555/405；**已填失焦 338/333**（浅灰 #9x，这就是"输两次"的根因） |
| 「记住密码」已勾 | 蓝色占比 `≥0.10` | `login.REMEMBER_CHECKED_RATIO` | — |
| 「屏蔽无效设备」已勾 | 蓝色占比 `>0.30`；`<0.10` 判未勾；中间态等 0.3s | `patrol.ensure_block_invalid` | — |
| 设备区内容占比 | `≥0.65` 算已加载 | `navigate.DEV_FILL_MIN` | 已加载 0.909 / 空态 0.357（中位色背景，偏离>18 的像素占比） |
| 轮巡面板 | 尺寸 380~640 × 500~780，最严白阈值 `min≥253`，**≥85% 落在主窗内** | `vision.find_white_panel` | 85% 这条是必须的：别的软件白窗口会冒充对话框 |
| 方案胶囊 | 宽 100~130 / 高 24~34 / 面积>1500 | `vision.count_blue_pills` | 用来判"方案真的列出来了" |

---

## 7. 问题台账

> 这是本文最重要的部分。**每条都有编号**，改完在提交信息里写 `fix(ISSUE-0X)`。
> 「需要的证据」= 没有它就别改，改了也是猜。

### P0 · 条件触发会静默闪退

#### ISSUE-01 标准用户账户下，日志和配置写不进 Program Files

- **现象**：程序双击后**什么都不发生**（窗口模式的 exe 没有控制台，异常无人可见）。或者能跑但 `logs/` 永远是空的、改配置保存不了。
- **根因**：`branding.data_dir()` 永远返回 exe 所在目录（`C:\Program Files\ESEzvizAssist`，**只有管理员可写**）。`main.py` 第 393 行 `log = get_logger()` 在 `try` 之外，而 `logger.get_logger()` 里 `os.makedirs(log_dir)` 遇到无权限直接抛 `PermissionError` → 进程退出，没有任何提示。
- **触发条件**：安装时用的是管理员账号 A（计划任务也绑 A），日常登录的是标准用户 B。或 B 是管理员组成员但**未提权**运行（手动双击不会提权）。
- **位置**：`app/branding.py: data_dir()`、`app/logger.py: get_logger()`、`app/ui_setup.py: _persist()`（`cfg.save()` 无 try）
- **修法**：
  1. `data_dir()` 加可写探测：能写就用 exe 目录（保持现状），不能写回落 `%LOCALAPPDATA%\ESEzvizAssist`，并把实际路径写进日志首行。
  2. `get_logger()` 整体 try：失败退化为 `logging.NullHandler()`，绝不让它抛。
  3. `cfg.save()` 包 try，失败用提示条告诉客户"配置没保存成功"。
- **需要的证据**：客户机 `whoami /groups | findstr 544` 的输出（看是否在管理员组）、`icacls "C:\Program Files\ESEzvizAssist"`。
- **风险**：低（纯兜底，正常路径行为不变）。**价值**：高——没有日志等于瞎。

### 已修复 · 1.0.5（留档，别回退）

#### ISSUE-11 剪贴板被别的程序占着 → 账号密码填不进去，整条流程停住 ✔ 已修

- **现象**（客户机第一台实测，2026-12-12 17:11）：提示条
  「已停止 · `[填写账号密码 0800]` 这一步没走通 · 意外错误 RuntimeError: 账号粘贴失败（剪贴板不可用）」。
- **根因**：`hid.set_clipboard_text()` 一次 `OpenClipboard` 失败就返回 False，`login._paste_into()`
  立刻抛 RuntimeError 终止全程。客户机上远控软件（ToDesk / 向日葵的剪贴板同步）、剪贴板历史工具、
  企业终端管控、输入法候选窗都会长期持有剪贴板，此时 `OpenClipboard` 返回 `ERROR_ACCESS_DENIED(5)`。
- **修法**：
  1. `_open_clipboard()` 重试 8 次（0.07s 起递增，合计约 1.4s）；失败后记 `_clip_bad_until`，
     120 秒内直接走降级，不再每个输入框白等 1.4 秒。
  2. 降级链（顺序是**实测**定的）：剪贴板 → `type_keys()` 真实按键（VK + 扫描码，等价手打）→
     `type_wm_char()` PostMessage WM_CHAR 到焦点窗口。
  3. `_paste_into()` 外层再重试 3 轮，全失败才抛错，错误文案写清排查方向。
  4. `--selftest` 增加「剪贴板可用」检查项，装机当场就能发现。
- **实测数据**（真客户端登录框，11 位账号，判据是框内像素）：

  | 方式 | 结果 |
  |---|---|
  | 剪贴板 Ctrl+V | 可用（首选） |
  | 真实按键 VK | **可用**（像素 0 → 546） |
  | PostMessage WM_CHAR | **可用**（像素 0 → 546） |
  | SendInput + KEYEVENTF_UNICODE | **不可用**（发 11 个字符，占位提示一动不动；Qt 忽略 VK_PACKET） |

- **端到端**：`tools/test_login_noclip.py` 把 `_open_clipboard` 打成永远失败，完整登录段
  **7.8 秒通过**，日志出现 `账号剪贴板不可用，已改用 keys 直输`。
- **别回退**：不要删 `type_keys`，不要改回「剪贴板失败即抛错」。

#### ISSUE-12 填表失败 = 整条流程终止 ✔ 已修

- **修法**：`login()` 捕获填表异常后**先直接点登录**——我们每次都帮客户端勾了「记住密码」，
  客户端自己很可能存着这套账号。能进主界面就继续干活，进不去才抛原异常。
  这样即使三条输入路全被安全软件拦死，只要客户端自己记得密码，客户仍能跑通。

#### ISSUE-13 运行中有人动鼠标 → 点错位置 / 报错 ✔ 已修（1.0.6 落点校验 / 1.0.7 初级锁 / **1.0.8 改只锁鼠标**）

#### ISSUE-13 细节（1.0.6 / 1.0.7 的原始记录，机制仍然有效）

- **现象**：客户机（或本机）在流程跑的时候动一下鼠标，流程报错停下。
- **根因**（两条，都是真机制，不是"手抖"）：
  1. `mouse_event` 的 down/up 作用于**按下那一刻的光标位置**。原实现是
     `SetCursorPos(x,y)` → `sleep(0.12)` → down/up。这 120 ms 里只要有人挪了鼠标，
     点击就落在别处——轻则点了没反应，重则点到别的按钮（关面板、切页、勾掉复选框），
     甚至把随后 `Ctrl+V` 的账号密码粘进别的程序窗口。
  2. 登录窗的 `rect` 在流程开始时取一次，之后填账号、填密码、点登录全用它换算坐标。
     中途窗口被拖走，所有坐标整体偏移，动作全落到窗口外。
- **修法**：
  - `hid.click` / `double_click` 改为「放好 → **回读确认** → 才按下」：
    `_place()` 用 `GetCursorPos` 校验落点（容差 6px），被抢走就再放一次共 3 次；
    仍放不住则**不按**并返回 `False`，由上层当"没点"重试。点击期间被抢的次数
    记在 `hid.interference_count()`。
  - `login._live_rect(rect, hwnd, log)`：每次动手前用 `GetWindowRect` 重读真实矩形，
    变了就按新位置重算并记一条日志；`_fill_credentials` 每格填之前、补填之前、
    点登录之前都刷一次。
  - `_paste_into` / `_click_login` / `_ensure_remember` 全部检查 `click` 返回值，
    失败就重试（0.4s 间隔），不再"点不中也当成功继续粘贴"。
  - 填表结束时把干扰次数写进日志：`填表期间鼠标被别人动过 N 次，已自动重试`。
- **验证**：`tools/test_interfere.py` 11 项全过 —— 正常点击返回 True；后台线程每 5 ms
  抢一次光标时 `click` 返回 False、计数 +1、且**光标没被留在目标点（证明没按下去）**；
  干扰停止后立即恢复；传过期矩形时 `_live_rect` 能纠偏。
- **为什么不用 `BlockInput`，改用低级钩子**（用户明确要求"跑的时候把鼠标锁住，除非报错或按 ESC 才解除"）：
  `BlockInput` 三处致命问题 —— ① 要管理员权限，标准用户账户直接失败；② 它把输入挡在系统层，
  连我们自己的 `GetAsyncKeyState` 也读不到，**ESC 取消永远检测不出来**，等于真把人锁死；
  ③ 进程被强杀时输入可能一直被封（微软只承诺"调用线程负责解除"，不保证进程死亡后恢复）。
  实现改为 `WH_KEYBOARD_LL` / `WH_MOUSE_LL`（`app/inputlock.py`）：
  - 钩子活在**本进程内**，进程消失钩子立刻失效 → 绝不会永久锁死，这是最关键的差别；
  - 回调按 `dwExtraInfo` 区分「人操作的」和「我们注入的」（`hid.EXTRA_INFO` 标记），
    我们的点击/按键照常通过，所以锁定期间程序自己还能干活；
  - `VK_ESCAPE` 单独放行 → `esc` 模块读得到，取消链路完整；
  - 不需要管理员权限；
  - 兜底：`lock_max_hold` 到点自动放行（1.0.8 起 180s、且受 `lock_hard_cap` 硬上限约束），主流程卡死也不会把用户困住；
  - `hid.release_all()` 注册了 `inputlock.stop`，任何报错/ESC/退出路径都会顺带解锁。
- **锁定的生命周期**：从「等桌面就绪之后」开始，到「`patrol.run()` 返回（轮巡已启动）」结束。
  为什么不在流程最开头锁：`wait_desktop_ready` 靠键鼠空闲判定要不要让人，先锁住的话
  人一动就被吞掉，程序会一直以为有人在用。为什么轮巡起来就解锁：那时不再需要模拟输入，
  再锁着客户电脑整天不能动，比锁不住严重得多。
- **验证**：`tools/test_interfere.py` 11 项 + `tools/test_inputlock.py` 10 项全过 ——
  后者证明：锁定后不带标记的鼠标移动被吞（光标不动）、带标记的移动生效、
  ESC 能穿到系统（`GetAsyncKeyState=0x8001`）、`hid.click` 在锁定下仍有效、
  `release_all()` 会顺带解锁、解锁后人的操作恢复。
- **残留风险**（未解决，记在这里）：逐字符输入（`type_keys` / `WM_CHAR`）被干扰时，
  可能只打进一部分字符。`paste_text` 会拿"发出字符数 < 总长"判失败并让上层重填，
  但如果发出数够、只是顺序或内容出错（丢了一个 keyup），像素复核只判"非空"看不出内容错，
  最终会被归因成"账号密码不对"。彻底解决要 OCR 读框内内容，成本高，暂不做。

#### ISSUE-14 「键鼠全锁」太狠，客户拿不回鼠标 ✔ 已修（1.0.8）

- **现象**：1.0.7 上线后键盘也被吞。真出问题时客户连任务管理器都按不出来、Alt+Tab 也失效，
  只能长按电源键；提示条只写"已锁定键鼠"，客户第一反应是"电脑死机了"。
- **用户决定（2026-12-12 17:38 / 17:40 两次修订的原话）**：
  "只需要锁定鼠标就行，从运行到结束不会超过 3 分钟，单次锁定不会超过 3 分钟。
   然后键盘是可以正常动的，任务管理器也能打开。下面提示也需要说明鼠标不能动防止误触，
   如需要鼠标可以 ESC 取消。"
- **改法**：
  1. `inputlock.start(block_keyboard=False)` —— **默认不装 `WH_KEYBOARD_LL`**，
     只装 `WH_MOUSE_LL`。键盘一个键都不碰，ESC / Ctrl+Shift+Esc / Alt+Tab 全部直达系统。
     配置 `lock_keyboard`（默认 false）留了一键回到全锁的开关，但注释写明不推荐。
  2. **硬上限**：`DEFAULT_MAX_HOLD = DEFAULT_HARD_CAP = 180`（3 分钟）。
     `kick()` 只续到 `_hard_deadline` 为止 —— 以前每个阶段 kick 一次就能无限续期，
     "最多锁 N 秒"根本不成立；现在从 `start()` 起算满 180s 无条件放行，kick 多少次都突破不了。
     这对应用户说的"跑一趟 3 分钟内结束"。`tools/test_inputlock.py` 的 H 项专门反证这一点
     （`max_hold=100, hard_cap=1.5`，每 0.2s kick 一次，1.6s 时自动放行）。
  3. 提示条第 3 行换成 `toast.HINT_MOUSE_LOCKED = "鼠标已锁定防误触 · 键盘正常，按 ESC 解锁鼠标"`，
     第 2 行阶段性文案（如"登录 · 正在填写账号密码"）照常滚动；解锁/取消/出错时各自覆盖回对应文案。
     排版验证靠新加的 `tools/preview_toast.py`（真画出来截图，DrawTextW 是单行不换行，长了会被截断）。
  4. 锁定前先 `hid.park_cursor()` 把光标挪到左上角 (5,5)，免得冻在画面中央挡住图标或按钮。
  5. 顺手修：取消后重跑时提示条残留「已取消」文案 / 错误态的加高+✕ 没收回去，
     现在 `tst.set(..., hint=HINT_DEFAULT, long=False, closable=False)` 整体复原。
- **验证**：`tools/test_inputlock.py` **14 项全过** —— 人的鼠标被吞、我们的鼠标放行、
  锁定期间按 F24 能穿到系统（证明键盘真的没锁）、ESC 穿透、锁定下 `hid.click` 正常、
  `release_all()` 顺带解锁、硬上限不被 kick 突破。`tools/preview_toast.py` 三态截图人工核对无截断。
- **残留（已接受的设计取舍）**：鼠标锁着时**点不了**任何东西，包括自己关掉助手 ——
  唯一出口是 ESC（或等满 3 分钟）。这是用户明确要的形态：提示条第三行把方法写在屏幕上，
  且锁定只在「启动→登录→轮巡起来」这段需要点鼠标的时间里存在，跑完立刻还回去。

### P1 · 会让流程停住（但有明确报错）

#### ISSUE-02 客户端自己的弹窗完全没处理

- **现象**：报「没找到视频监控入口」或「一直是组织下无设备」，但客户说"界面明明正常"。日志里所有 `score=` 都远低于阈值。
- **根因**：公告 / 版本升级提示 / 活动页盖住卡片区或设备区时，视觉匹配全空。程序不会去关弹窗，报错文案只能写一句"可能被弹窗遮挡"。
- **影响面**：**这是客户机最常见的失败形态**，而且报错方向是错的，会被误判成"没权限"。
- **位置**：缺失能力，应新增 `app/popup.py`
- **修法**：`page_state()` 之前插一层：主窗内若出现"大面积非界面基线色区域 + 已知关闭按钮模板命中"，点关闭按钮再继续。**只在模板命中时才点**，不能靠猜坐标。
- **需要的证据**：客户机弹窗的**全屏截图**（`logs/shots/` 或让客户 `PrtSc` 一张），要能从中裁出关闭按钮做模板。
- **风险**：中（点错东西会误触），所以判定必须"模板命中 + 区域在主窗内"双条件。

#### ISSUE-03 设备只拉回一部分，判不出来

- **现象**：轮巡能开，但只播三四台，客户说"我这儿有三十台"。
- **根因**：判据只有"设备区内容占比 ≥0.65"。拉回 5 台就够 0.65 了，判不出"不全"。
- **修法**（三选一，按现场可得信息选）：
  1. 数设备卡片：固定行高推算（最糙但最快）；
  2. 看左栏滚动条位置（有滚动条=内容超出可视区，不能反推总数）；
  3. 连续两次刷新后截图做差异，稳定了才继续（能防"还在加载"，但判不出"少拉"）。
- **需要的证据**：客户机设备列表的截图（含"全部设备"下拉里的总数，如果有）。
- **风险**：中。

#### ISSUE-04 方案列表为空，被判成"一直加载中"

- **现象**：卡 95 秒后报「方案列表一直转圈，超过 95s 没出来」。客户去客户端里一看，账号**根本没有轮巡方案**。
- **根因**：`detect_state()` 里「面板在、无 fail 模板、无蓝色胶囊」= `loading`。方案真的为空时也满足这个条件，于是无限等于 loading。
- **修法**：`loading` 持续超过 N 秒（比如 30s）后，改判 `empty`，报准确文案：「账号下没有可用的轮巡方案，请先在客户端里新建一个」。同时把这条作为**不可自动恢复**错误，不要再耗 600 秒重试。
- **需要的证据**：无（纯逻辑缺陷，可直接改）。
- **风险**：低。**这是性价比最高的一条**。

#### ISSUE-05 「开机延迟」设置是死的

- **现象**：客户在设置窗口把「开机延迟」改成 30 秒，保存，重启，还是 8 秒就开始接管。
- **根因**：`startup_delay` 只写进 `config.json`，但计划任务的延迟在**安装时**由 `core.enable_autostart(install_dir, delay=8)` 写死进 XML，运行时没有任何地方读这个配置。`app/autostart.py: ensure()` 调 `repair_autostart()` 也是用默认 8。
- **修法**：`ensure()` / `--repair-autostart` 时读 `cfg.get("startup_delay")` 传给 `repair_autostart(install_dir, delay)`；或者干脆把这个输入框从设置窗口删掉（诚实一点）。**倾向改实现**，因为客户机慢的时候这个参数很有用。
- **需要的证据**：无。
- **风险**：低。

#### ISSUE-06 四个配置项是"假接线"（写了但没人用）

配置里有，代码里 `grep` 不到任何使用点。下一个接手的人会以为它们生效。

| 配置键 | 声明位置 | 实际状态 |
|---|---|---|
| `action_delay` | `config.DEFAULT` | **无人使用**（点击后的等待是各调用点硬编码的 `after=`） |
| `remember_password` | `config.DEFAULT` | **无人使用**（`login._ensure_remember` 无条件勾上） |
| `plan_name_keyword` | `config.DEFAULT`（注释还写着"优先按方案名匹配"） | **无人使用**，`patrol.select_plan()` 只认 `plan_index` |
| `user_guard` | `config.DEFAULT`（注释"检测到用户接管鼠标时暂停"） | **无人使用**，这个功能不存在 |

- **修法**：要么实现，要么从 `DEFAULT` 里删掉并在 README 注明。**不要留着骗人**。
- **风险**：删掉低；实现 `plan_name_keyword` 需要 OCR 或方案名模板，成本高，建议先用 `plan_index` 并在 UI 上把说明写清楚。

### P2 · 边界情况

#### ISSUE-07 登录结果 12 秒是硬编码

- 超慢机器上"登录成功但主界面 12 秒还没渲染完"会判失败，然后走网络探测 → 走重试，白烧 85 秒。
- 修法：提成配置 `login_result_timeout`（默认 12），`_wait_login_result` 读它。
- 风险：低。

#### ISSUE-08 多显示器 / DPI 非 100% 会错位

- 抓图是整块虚拟桌面（`all_screens=True`），但所有坐标按主屏算。客户端落在副屏时坐标全偏。
- `--selftest` 只检查主屏分辨率 ≥1920×1080，**没检查客户端窗口在不在主屏**。
- 修法：自检里加一条「客户端窗口 rect 是否在主屏内，不在就警告」；彻底解决要把所有坐标按 `monitor_from_window` 归一化（工作量大）。
- 风险：低（自检）／高（归一化）。

#### ISSUE-09 `tpl/dlg_title.png` 是死模板

- 代码里 0 处引用（早期用"找对话框标题"定位，后来改成"找大白面板"）。
- 修法：删文件，同时把它从 `main.selftest()` 的必需模板列表里确认没有（当前列表里没有它，安全）。
- 风险：无。

#### ISSUE-10 在线更新在国内太慢

- GitHub 直连实测 **33KB/s**，57MB 要下半小时。现在靠 `update_accel`（`ghfast.top` 101KB/s、`gh-proxy.com` 37KB/s）多源 + 慢速换源 + 断点续传顶着。
- 根治：把 zip 放国内对象存储（OSS/COS），`update_url` 指自制 JSON 清单（`config.DEFAULT` 里已有格式说明）。
- **注意**：`dist/version.json` 的 `url` 字段现在是**占位符**（"把 zip 传上去，这里换成真实下载地址"）。走自制清单就必须手改，忘了就是客户点更新 404。
- 风险：低（改配置）。

---

## 8. 配置项：真接线 vs 假接线

**真接线**（改了就生效，改完重启程序即可，不用重新打包）：

| 键 | 默认 | 作用位置 |
|---|---|---|
| `startup_delay` | 8 | ⚠️ 只在 UI 里写，实际不生效（ISSUE-05） |
| `client_exe` / `client_version` | — | `launcher` |
| `plan_index` | 0 | `patrol.select_plan()` |
| `block_invalid_devices` | true | `patrol.ensure_block_invalid()` |
| `auto_fullscreen` | true | `patrol.run()` |
| `ready_timeout` / `ready_poll_ms` / `input_idle_ms` | 45/500/1500 | `launcher` |
| `lock_input` | true | `main._engage_input_lock()` → `app/inputlock.py`。**执行期间只锁鼠标**（`WH_MOUSE_LL` 吞掉人工鼠标事件，键盘不受影响，程序自己注入的点击照常）；轮巡起来后自动解锁 |
| `lock_keyboard` | false | 同上。设 true 才会额外装键盘钩子（**不推荐**：键盘一锁任务管理器就按不出来，见 ISSUE-14） |
| `lock_max_hold` | 180 | 同上。单个阶段最多锁多少秒，超时自动放行 |
| `lock_hard_cap` | 180 | 同上。整场会话绝对上限（3 分钟），`kick()` 续期也突破不了 |
| `launch_timeout` | 90 | `launcher.wait_client_ui()` |
| `login_timeout` | 60 | `login._wait_login_window()` |
| `login_net_retry_delays` | `[5,8,12,15,20,25]` | `login.login()` |
| `page_timeout` | 15 | `navigate.enter_video_page()` |
| `ensure_device_loaded` | true | `navigate.ensure_devices_loaded()` |
| `device_refresh_max_clicks` / `_budget` / `_wait` / `_poll` | 150/900/2.2/0.35 | 同上 |
| `device_fill_min` | 0.65 | 同上（运行时改模块级 `DEV_FILL_MIN`） |
| `plan_load_timeout` | 95 | `patrol.ensure_plans_ready()` |
| `retry_max_clicks` / `retry_total_budget` | 200/600 | 同上 |
| `retry_interval_start` / `_step` / `_max` | 1.5/0.2/3.0 | 同上 |
| `retry_reopen_after` / `retry_reopen_wait` | 15/3.0 | 同上 |
| `error_toast_linger` | 0 | `main.hold_error_toast()`（0=常驻到点 ✕） |
| `update_url` / `update_token` / `update_mirrors` / `update_accel` / `update_min_speed_kb` | — | `update.py` |

**假接线**：`action_delay`、`remember_password`、`plan_name_keyword`、`user_guard`（见 ISSUE-06）。

---

## 9. 现场排障手册

### 第一步：拿日志

客户机日志在 **exe 同目录**：`C:\Program Files\ESEzvizAssist\logs\assist.log`（2MB × 5 滚动），截图在 `logs\shots\`（出错时自动全屏截），自检结果在 `logs\selftest.txt`。

让客户点设置窗口的「查看日志」即可打开该目录；或远程跑：

```powershell
Compress-Archive -Path "C:\Program Files\ESEzvizAssist\logs\*" `
  -DestinationPath "$env:USERPROFILE\Desktop\assist-logs.zip" -Force
```

没有日志？→ 直接看 ISSUE-01（写权限），先按那条修。

### 第二步：按现象定位

| 客户说 | 日志里搜 | 结论 |
|---|---|---|
| 装完重启，什么都不发生 | `开机自启` | 有「已修复」= 自启坏了被自愈；有「跳过自检」= 读不到任务定义；**完全没有启动记录** = 任务没触发（账户不对，见 ISSUE-01） |
| 提示「没找到视频监控入口」 | `score=` | 卡片分数 0.6~0.79 = 界面变了/缩放不对；**全 <0.5** = 被弹窗遮挡（ISSUE-02）或还在别的页面 |
| 提示「一直是组织下无设备」 | `内容占比` | 一直 0.3x = 就是空（网络/权限）；在 0.4~0.6 反复 = 正在加载，调 `device_refresh_budget` |
| 提示「方案一直加载失败」 | `第 N 次点「点击重试」` | N 很大还没恢复 = 客户端连不上服务器，不是助手的错 |
| 提示「方案一直转圈」 | `方案列表加载中` | 见 ISSUE-04，可能根本没有方案 |
| 提示「账号或密码不对」 | `网络探测 = 通` | 真的是账号密码问题，或出现验证码（人工处理）；**绝不连续重试**，会锁号 |
| 提示「网络异常」 | `网络重试 i/6` | 客户机网络/代理/防火墙问题，助手已尽力（85 秒） |
| 卡在「填账号密码」 | `像素` | 剪贴板被占用，或客户端没接受键盘输入（前台被抢） |

### 第三步：现场救急命令

```bat
:: 修开机自启（不用重装）
"C:\Program Files\ESEzvizAssist\ESEzvizAssist.exe" --repair-autostart

:: 环境自检（只读，不点鼠标）
"C:\Program Files\ESEzvizAssist\ESEzvizAssist.exe" --selftest

:: 手动重建正确的计划任务（XML 由模板生成，避免手写踩坑）
python tools\gen_task_xml.py task.xml
```

---

## 10. 构建 · 测试 · 发布

### 一键打包（改完代码）

```bat
build.bat
```

内部顺序（**任何一步失败都会停，不会产出半成品**）：
1. PyInstaller `--onedir --windowed`
2. `postbuild.py`：剔 `pythonwin`（它的 `win32ui.pyd` 带 `mfc140u.dll`，VC++ Redist 不含 MFC，客户机会起不来）、剔 opencv ffmpeg（省 12MB）、扫全部 `.pyd/.dll` 比对系统白名单
3. `make_example_config.py`：生成干净配置（**绝不把开发机的 DPAPI 密文带出去**）
4. `pack_release.py`：打 zip + `version.json`
5. `make_setup.py`：打 `Setup.exe`

### 必须跑的测试

```bat
:: 端到端装→验→卸（19 项断言），会真的装到 C:\Program Files
python tools\test_setup.py "dist\ESEzvizAssist-<版本>-Setup.exe"

:: 连续登录压测（会反复杀客户端、冷启动，注意别在客户机上跑）
python tools\stress_login.py --rounds 10
```

`test_setup.py` 跑之前如果本机已装旧版，先把它移走（脚本会装到同一目录，覆盖会混淆判断）。

### 发版（GitHub Release）

```bat
:: 1. 改版本号（两处）
::    app\branding.py  VERSION = "1.0.5"
::    build_setup\version_info.txt  里的 1.0.4 全改
:: 2. 打包
build.bat
:: 3. 发布（复用 Windows 凭据管理器里已登录的 GCM，无需 PAT）
python tools\publish_release.py --notes "修复：……"
```

**网络注意**（本机踩过）：`git config` 里的 `socks5h://127.0.0.1:7897`（Clash）已失效。可用的是环境变量 `https_proxy=127.0.0.1:11571`（WorkBuddy 服务代理）。`git push` 需要显式指定：

```bash
git -c "http.https://github.com.proxy=http://127.0.0.1:11571" \
    -c http.version=HTTP/1.1 -c http.postBuffer=52428800 push origin HEAD
```

GCM 不认 socks，需要 `GCM_HTTP_PROXY=http://...`；`publish_release.py` 走直连即可（当前直连可用）。

---

## 11. 版本历史

| 版本 | 关键变化 |
|---|---|
| `1.0.0` | 首个可用版本（69.4MB）。视觉链路全通 |
| `1.0.1` | 下载断点续传 + 自动重试 + 免费 CDN 多源；过滤 socks 代理；剔除 opencv ffmpeg（-12MB） |
| `1.0.2` | 修「账号密码输两次」（失焦文字渲染成浅灰，旧暗像素阈值数不到）；新增「服务器开小差了」错误页自动重新加载；日志/配置改到 exe 同目录；**删掉了登录频率护栏**（用户否决：正常每次开机只登录一次） |
| `1.0.3` | 新增单文件安装包（65MB），默认装 `C:\Program Files\ESEzvizAssist`；UAC manifest；计划任务 HighestAvailable；依赖体检固化进打包流程 |
| `1.0.4` | **修「装完重启不自动启动」**：计划任务 `<Command>` 里带了引号和 `--auto`，任务计划程序按整串找文件 → 登录触发 `0x80070002`，而 `schtasks /Create` 返回 0，安装器误判成功。改为 `<Command>` 裸路径 + `<Arguments>--auto`；建完回读校验；程序启动自检自愈；`--repair-autostart` 入口；卸载清残留任务定义 |
| `1.0.5` | **修「客户机第一台剪贴板不可用」**：`OpenClipboard` 一次失败就抛异常 → 重试 8 次 + 120s 冷却 + 降级链（剪贴板 → VK 按键 → WM_CHAR）；填表彻底失败时先直接点登录（已勾记住密码）；补 `restype` 防 64 位指针截断 |
| `1.0.6` | **修「动一下鼠标就点偏」**：`click` 改「放好→回读→才按下」，`login` 每次动手前重读窗口 rect |
| `1.0.7` | **执行期间真锁输入**（`app/inputlock.py`，低级钩子 + `dwExtraInfo` 区分人/程序）。⚠️ 这一版把键盘也锁了，见 1.0.8 |
| `1.0.8` | **改成只锁鼠标**（用户否决全锁：任务管理器按不出来）：只装 `WH_MOUSE_LL`，键盘完全不受影响；硬上限 180s（`lock_hard_cap`，`kick()` 突破不了）；提示条第 3 行写明「鼠标已锁定防误触 · 键盘正常，按 ESC 解锁鼠标」；新增 `tools/preview_toast.py` 复核提示条排版 |

---

## 12. 改动守则（红线）

### 六条红线

1. **不允许在 `hid.click` 与释放之间插入任何可能抛异常的代码**。漏放键 = 整机失去输入，客户只能重启。
2. **任何异常路径都必须先 `hid.release_all()` + `park_cursor()`**。`main.py` 的 `finally` 已经兜了一层，但新增的线程/循环里要自己做。
3. **不要把 `ok` 和 `kind` 的顺序搞反**。`autostart_state()` 返回 `(ok, kind, detail)`；曾经写成 `(kind, ok, detail)`，调用方解包后 `ok` 拿到字符串 `"task"` **恒为真**，自愈永不触发。
4. **读不到状态 ≠ 状态是坏的**。`task_state()` 用三态 `True/False/None`；把 `None` 当 `False` 会导致每次启动都重建一次任务，开机两个实例抢鼠标。
5. **不要在轮巡运行中做视觉判定**（界面被压暗，模板全失效）。
6. **不要用"固定 sleep"代替状态轮询**。已踩过：找卡片固定 `sleep(1.2)`，压测 10 轮里 9 轮第一次都匹配不到，每轮白等。

### 改一处必须回归什么

| 改了 | 必须验 |
|---|---|
| `login.py` 任何阈值 | `tools/calib_login.py` 重新标定 + 跑 10 轮 `stress_login.py`（重点看"是否只填一次"） |
| `navigate.py` 页面判据 | 手动跑三种前置状态：工作台 / 已在视频页 / 已在轮巡中（重跑助手不能报错） |
| `patrol.py` 比例坐标 | 主窗最大化与非最大化各跑一次（面板尺寸会变） |
| `installer/core.py` 计划任务 | 装完必须 `--selftest` + `Start-ScheduledTask` 实跑，看 `LastTaskResult` 是否 0（**返回码 0 不算成功**） |
| `update.py` 下载层 | 断开网络一次、限速一次、断点续传一次 |
| 任何新增模板 | 正常界面下必须"不该命中的地方不命中"（跑全屏扫一遍，看次高分数） |

---

## 13. 已踩过的坑（别再踩）

1. **`schtasks /Create` 返回 0 ≠ 任务可用**。必须回读 XML 校验：`<Command>` 是裸路径、文件存在、带 `--auto`。这是 1.0.3 的事故根因。
2. **CIM 注册的任务有时只在服务缓存里、磁盘无文件**。`Unregister` 后再 `Register` 才会落盘；校验要"文件 → schtasks API"两级回退。
3. **`schtasks` 可能被组策略禁用并抛异常**，中断整个卸载流程（目录和快捷方式全残留）。每步必须独立 try。
4. **`WS_GROUP` 是 `0x00020000`，不是 `0x20`**。后者在 BUTTON 类是 `BS_LEFTTEXT`，会把复选框方框挪到文字右边。
5. **桌面路径不能写死**。本机桌面在 `d:\我的文档\Desktop`。用 `SHGetFolderPathW(CSIDL_DESKTOPDIRECTORY)`。
6. **更新器的 bat 不能依赖 PATH**：`find` 会被 Git 自带的 GNU find 抢走。
7. **`WMI` 启动客户端时 `ExecMethod` 不能传 `CommandLine=` 关键字**（pywin32 签名是位置参数）。写错会静默落到 subprocess 兜底，客户端挂在助手进程树上，助手退出时被一起回收。
8. **`focus_window` 判定要放宽到"同进程窗口在前台"**。`GetForegroundWindow()` 返回的常是 Qt 另一个顶层 hwnd，严格相等永远不成立 → 假失败 + 白等 1.8s。
9. **包装成 `.exe` 后没有 stdout**，`print` 看不到。所有诊断信息必须落文件。
10. **`_MEIPASS` 是 `_internal` 子目录**，日志/配置放那里会被升级覆盖冲掉。
11. **`OpenClipboard` 在客户机上随时可能失败**（远控的剪贴板同步、贴板历史、终端管控）。
    一次失败就抛异常 = 整个程序停在第一个输入框——客户机第一台就是这么挂的。
    任何"系统级共享资源"的调用都必须有重试 + 降级，不能假设一次成功。
12. **`SendInput + KEYEVENTF_UNICODE` 对 Qt 输入框无效**。Qt 的 `QWindowsKeyMapper`
    直接忽略 `VK_PACKET`，11 个字符发出去、占位提示一动不动。要走真实 VK 按键或 WM_CHAR。
13. **`ctypes` 调 Win32 必须声明 `restype`**。`GlobalLock` / `GlobalAlloc` /
    `GetForegroundWindow` 返回的是句柄或指针，默认按 C `int` 返回会截掉高 32 位——
    指针被截断后 `memmove` 会写坏别的内存。
14. **`mouse_event` 点在「当时的光标位置」**，不是你 `SetCursorPos` 的那个点。
    `SetCursorPos(x,y)` → `sleep(0.12)` → down/up 之间存在竞态，人手一挪就点偏。
    凡是"先移再点"的写法都必须回读 `GetCursorPos` 确认，见 ISSUE-13。
15. **pywin32 的 `mouse_event` / `keybd_event` 把 `dwExtraInfo` 当 C `long`**，
    传 0x80000000 以上会 `OverflowError`。要传满 32 位就自己声明原型：
    `argtypes=[c_uint, c_long, c_long, c_ulong, c_size_t]`，直接调 `USER32.mouse_event`。
16. **`WH_*_LL` 的钩子回调是在「装钩子的那个线程」处理消息时被调用的**，
    所以那个线程必须有消息泵（`PeekMessage` 循环）。没有消息泵的话钩子装得上、
    但回调永远不触发——表现为"锁定没生效"。
17. **缓存的窗口 `rect` 会过期**。人在拖窗口时，用旧 rect 换算出的坐标会整体偏移，
    动作落到窗口外。每次动手前重读 `GetWindowRect`，不要一次取用到底。
18. **锁键盘是个坏主意**。第一版为了保险把 `WH_KEYBOARD_LL` 也装上了，结果客户真出问题时
    连任务管理器都按不出来、Alt+Tab 也失效，只能长按电源键 —— 比"有人动鼠标"严重得多。
    我们的键盘只用来自动填账号密码，那可是自己注入的（带 `EXTRA_INFO` 标记），
    钩子本来就放行，所以锁键盘**一点收益都没有**。现在只锁鼠标，键盘一个键都不碰。
19. **`kick()` 式续期会把"最多锁 N 秒"变成空话**。`lock_max_hold` 只限制单个阶段，
    而每个阶段都会 `kick()` 一次 —— 流程只要不停，锁就永不到期。
    必须额外有 `lock_hard_cap`：从 `start()` 起算的绝对上限，`kick()` 只能
    `min(now + max_hold, hard_deadline)`，越不过去。测试里要用"疯狂 kick"反证。

---

## 14. 待决策（需要人拍板）

| # | 事项 | 选项 |
|---|---|---|
| 1 | 下一版做哪些 | A. 只修 ISSUE-04 + ISSUE-05 + ISSUE-01（低风险，一次上机验）；B. 加上 ISSUE-02 弹窗处理（要客户机截图）；C. 先不动，攒着 |
| 2 | 客户机问题定性 | 是"跑通但慢"（→ 只调配置）还是"卡在某步"（→ 按 §9 拿日志定位） |
| 3 | 更新分发 | 继续用 GitHub（33KB/s）+ 加速站，还是上国内对象存储 |
| 4 | 假接线配置项 | 实现 `plan_name_keyword`（需 OCR）还是删掉 |
