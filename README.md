# 萤石云商业居自动助手

> ⚠️ **接手/改代码前先读 [`HANDOFF.md`](HANDOFF.md)** —— 现状快照、问题台账、改动红线、构建发布流程都在那里。
> 本文（README）是初版写的，第四节「部署到客户机」（`install_task.py` 那套）和第七节「在线更新」的部分细节**已被 v1.0.3+ 的安装包体系取代**，以 HANDOFF.md 为准。

把萤石云客户端（`ESEzvizClient.exe`）每天的重复操作自动化：**开机自启 → 自动登录 → 进视频监控 → 拉设备列表 → 开轮巡 → 切全屏四宫格**，全程不需要人干预。

原来的实现是按键精灵（`.q` + 大漠插件），不可维护、不能 Git 管理、客户机出问题只能远程连过去看。这个版本用 Python 重写，打包成单目录 exe，支持开机自启和**在线更新**。

---

## 一、技术栈与基准

| 项 | 值 |
|---|---|
| 语言 | Python 3.13 |
| 视觉 | OpenCV 模板匹配（不依赖坐标硬编码） |
| 输入 | SendInput（键鼠）+ 剪贴板粘贴（Qt WebEngine 只认 Ctrl+V） |
| 界面 | 纯 ctypes 调 Win32，零第三方 UI 依赖 |
| 打包 | PyInstaller `--onedir --windowed` |
| 分辨率基准 | 1920×1080 / DPI 100% |
| 客户端版本 | ESEzvizClient 2.9.2.64177 |

---

## 二、运行链路

```
开机（计划任务，延迟 8s）
  └─ 右下角提示条出现（不弹窗口，客户知道助手在跑）
      └─ 等桌面就绪（分辨率 + 任务栏 + 键鼠空闲 1.5s）
          └─ 拉起客户端（已在跑则直接接管）
              └─ 登录（每次重填账号密码）
                  └─ 工作台 → 点「视频监控」卡片
                      └─ 检查设备列表（「组织下无设备」→ 反复点刷新）
                          └─ 打开轮巡 → 方案加载失败就点重试（上限 200 次 / 600s）
                              └─ 选方案 → 勾「屏蔽无效设备」→ 开始轮巡
                                  └─ 全屏四宫格
```

**任意时刻按 ESC 都能取消**，实测按键→停止 36ms。取消后弹设置窗口，可以当场改账号密码。

**执行期间鼠标会被锁定**（从启动客户端到轮巡跑起来这一段，最长 3 分钟）：光标不动、点不动，
是为了防止误触把画面点乱。**键盘完全不受影响** —— 任务管理器、Alt+Tab、输入法都正常。
要用鼠标就按一下 **ESC**：立即解锁并取消本次流程。右下角提示条第三行一直写着这句。

---

## 三、目录结构

```
ESEzvizAssist/
├─ main.py                入口：单实例、模式判定、流程编排、错误收尾
├─ app/
│  ├─ esc.py              ESC 监听（GetAsyncKeyState 0x8001，含累计位），sleep 可中断
│  ├─ hid.py              键鼠注入 + release_all（任何异常路径都必须先放键）
│  ├─ inputlock.py        执行期间只锁鼠标（WH_MOUSE_LL；键盘不碰，ESC 解锁，硬上限 180s）
│  ├─ winapi.py           窗口查找、焦点、DPI、WMI 启动
│  ├─ vision.py           抓屏 + 模板匹配
│  ├─ navigate.py         进视频监控页 / 设备列表刷新 / 页面状态判定
│  ├─ login.py            登录，网络异常与账号异常分类重试
│  ├─ patrol.py           轮巡对话框：方案加载、重试、开始、全屏
│  ├─ launcher.py         桌面就绪检测、客户端启动与查重
│  ├─ ui_setup.py         主窗口（账号密码 / 方案 / 开机延迟 / 检查更新）
│  ├─ winui.py            极简 Win32 控件封装
│  ├─ toast.py            右下角提示条（点击穿透、错误态常驻带 ✕）
│  ├─ update.py           在线更新：查清单 → 下载 → 校验 → 覆盖 → 重启
│  ├─ config.py           配置读写，密码 DPAPI 加密
│  ├─ branding.py         程序名 / 版本 / 图标路径
│  └─ logger.py           日志（logs/assist.log，按天切）
├─ tpl/                   模板图（轮巡图标、视频监控卡片、刷新按钮…）
├─ assets/                程序图标
├─ tools/
│  ├─ make_icon.py        生成 app.ico
│  ├─ make_example_config.py  生成可外发的干净配置（清空账号密码）
│  └─ pack_release.py     打发布 zip + 生成 version.json
├─ install_task.py        安装/卸载开机自启计划任务
├─ build.bat              一键打包 + 打发布包
└─ config.json            ← 不提交！账号密码在这里
```

---

## 四、部署到客户机

1. 把整个 `dist\ESEzvizAssist` 目录拷到客户机（比如 `D:\ESEzvizAssist`）
2. 双击 `ESEzvizAssist.exe`，第一次会弹设置窗口，填账号密码 → 点「保存并开始运行」
3. 安装开机自启：`python install_task.py`（需要管理员权限）

之后每天开机，客户只会看到右下角一个提示条，然后客户端自己登录、进全屏。

**换机器必须重填账号密码** —— 密码用 DPAPI 加密，只有加密时那台机器的那个 Windows 用户能解开。

---

## 五、启动形态

| 场景 | 行为 |
|---|---|
| 计划任务（带 `--auto`） | 不显示任何窗口，只有右下角提示条 |
| 双击图标（不带参数） | 弹设置窗口，点「保存并开始运行」才接管 |
| 双击但已有实例在跑 | 弹窗口但只能改配置，右下角是「关闭」，不会起第二个 |
| 运行中按 ESC | 弹设置窗口，保存后 5 秒倒计时自动重跑 |

关闭窗口一律走右上角 **✕**。

---

## 六、打包与发版

```bat
build.bat
```

产出：

- `dist\ESEzvizAssist\` —— 可直接拷到客户机的目录
- `dist\ESEzvizAssist-<版本>.zip` —— 在线更新用的安装包（已排除 config.json）
- `dist\version.json` —— 更新清单

版本号在 `app/branding.py` 的 `VERSION`，发版前先改。

---

## 七、在线更新

### 客户端侧

设置窗口点「检查更新」→ 检查清单 → 有新版本就问一句 → 自动下载（按钮上显示百分比）→ 解压 → 旧程序退出 → 覆盖安装 → 自动打开新版本。

整个过程客户只需要点两次：**检查更新** + **是**。

### 清单格式

`config.json` 里的 `update_url` 指向一个 JSON，两种格式都认。

**方式 A：自制精简清单**（推荐，放自己的服务器/对象存储）

```json
{
  "version": "1.0.1",
  "url": "https://example.com/ESEzvizAssist-1.0.1.zip",
  "size": 20123456,
  "sha256": "abc123...",
  "notes": "修复设备列表刷新"
}
```

**方式 B：GitHub Releases API**

```
https://api.github.com/repos/<owner>/<repo>/releases/latest
```

自动取 `tag_name` 当版本、`assets` 里第一个 `.zip` 当安装包。私有仓库要另外配 `update_token`（只读令牌）。

### 更新时保留什么

`config.json` 和 `logs/` **不会被覆盖** —— 账号密码（DPAPI 加密）和排查日志都留着。更新器 robocopy 用 `/XF config.json /XD logs` 排除，`pack_release.py` 打包时也跳过，双保险。

### 发一版新版本的完整流程

1. 改 `app/branding.py` 里的 `VERSION`
2. 跑 `build.bat`
3. 把 `dist\ESEzvizAssist-<版本>.zip` 传到下载地址
4. 把 `dist\version.json` 里的 `url` 改成真实地址，传到 `update_url` 指向的位置
5. 客户机点「检查更新」

---

## 八、关键配置项（config.json）

| 键 | 默认 | 说明 |
|---|---|---|
| `startup_delay` | 8 | 登录 Windows 后等几秒开始 |
| `device_refresh_max_clicks` | 150 | 设备列表最多点几次刷新 |
| `device_refresh_budget` | 900 | 设备刷新最多花几秒 |
| `retry_max_clicks` | 200 | 轮巡「方案加载失败」最多点几次重试 |
| `retry_total_budget` | 600 | 上述重试最多花几秒 |
| `error_toast_linger` | 0 | 出错提示条常驻秒数，0 = 一直显示到客户点 ✕ |
| `update_url` | GitHub API | 更新清单地址 |
| `update_token` | 空 | 清单需要鉴权时填只读令牌 |

---

## 九、踩过的坑（改代码前先看）

1. **Qt WebEngine 只认剪贴板粘贴**，模拟 V 键必须带扫描码（`MapVirtualKey(0x56)`），否则字符翻倍。
2. **轮巡运行中整个界面会被压暗**，所有模板匹配失效，此时不能再做任何视觉判断。
3. **设备为空时左下角轮巡图标会整个消失**，所以页面判定必须同时认顶部「视频监控」标签。
4. **点完刷新有「加载中」空档**：占位图标先消失、设备还没出来。必须用设备区内容占比判定，不能靠「没看到空态图标」。
5. **Qt 左栏是固定像素布局**，窗口放大时控件不跟着缩放，搜索区必须用像素框而不是比例框。
6. **`WS_GROUP` 是 `0x00020000`，不是 `0x20`** —— 后者在 BUTTON 类里是 `BS_LEFTTEXT`，会把复选框方框挪到文字右边。
7. **更新器的 bat 不能依赖 PATH**：`find` 会被 Git 自带的 GNU find 抢走，用全路径或干脆不用。

---

## 十、许可

内部工具，未公开分发。
