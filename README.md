# Azur Promilia Kibo Organizer

《蓝色星原：旅谣》奇波小屋本地视觉整理工具，提供桌面端界面与命令行两种使用方式。

[![Release](https://img.shields.io/github/v/release/ChitandaMayaka/azur-promilia-kibo-organizer)](https://github.com/ChitandaMayaka/azur-promilia-kibo-organizer/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/ChitandaMayaka/azur-promilia-kibo-organizer/ci.yml?label=CI)](https://github.com/ChitandaMayaka/azur-promilia-kibo-organizer/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-blue.svg)](https://www.microsoft.com/windows)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)

工具完全基于屏幕图像识别（OpenCV + 离线 `RapidOCR`）和本地奇波图鉴数据运行，不读取或修改游戏内存与客户端文件。整体流程分为三步：**全箱只读扫描 → 本地查看与手动调整 → 自动勾选待放生奇波**，执行完成后停留在游戏放生确认界面，不会点击最终的【确认放生】。

---

## 主要功能

- **多分辨率适配**：基于 16:9 归一化布局，支持 `1280×720` 至 `3840×2160`（4K）窗口模式或无边框全屏。
- **稀有与状态保护**：自动识别并保留闪光、异色、星彩、已锁定以及处于家园中 / 出战中 / 骑乘中 / 特殊状态的奇波；内置幻兽、剧情专属及蛋池限定白名单，可在界面或配置文件中自由增删。
- **改名兼容与跨阶段筛选**：综合专属技能名、名称与像素图标识别物种，玩家自定义改名仍可正常匹配；普通奇波默认按进化系合并不同成长阶段比较资质与潜能素材，同时确保每个成长阶段至少保留 1 只。
- **潜能训练筛选**：每组保留综合资质最高的一只，并按可配置的维度评级门槛与名额保留潜能训练素材（可选同步覆盖同形态稀有奇波的培养需求）。
- **人工复核与随时中止**：物种或六维识别置信度偏低的条目归入「人工复核」，不参与自动勾选；执行勾选前会校验槽位图像与右侧详情信息，运行期间随时按 `F12` 或将鼠标移至屏幕左上角可立即中止。
- **桌面界面与便携目录**：基于 `pywebview` 的离线桌面窗口，开始扫描/勾选时自动最小化避免遮挡游戏；用户配置与扫描记录保存在程序同目录，删除文件夹即可清理。

---

## 界面预览

### 整理工作台
扫描完成后可在界面内按分类、箱号或关键词筛选，查看六维评级（`★` 表示游戏内推荐属性），并支持对单只奇波手动改为保留或将对应物种加入白名单。

![整理工作台](docs/screenshots/workbench.png)

### 整理策略配置
内置 4 套筛选预设，可调整推荐/非推荐属性的评级门槛、保留名额、排序方式与跳过箱号；修改参数后会基于最近一次扫描记录实时计算放生数量变化。

![整理策略配置](docs/screenshots/strategy.png)

### 保护白名单图鉴
内置 215 种图鉴奇波与像素图标，可按名称、进化系或 ID 检索，并直接管理自定义保护与排除名单。

![保护白名单图鉴](docs/screenshots/whitelist.png)

---

## 快速开始

### 方式一：免安装版（Windows）

1. 前往 [Releases](https://github.com/ChitandaMayaka/azur-promilia-kibo-organizer/releases) 下载最新的 `AzurPromilia-KiboOrganizer-v*-win64-portable.zip`。
2. 解压至任意目录，双击 `KiboOrganizer.exe` 启动（无需安装 Python，不写入注册表）。
3. 个人配置保存在同目录 `config/protected_rules.yaml`，历史扫描数据与 HTML 报告保存在 `runs/`；升级版本时保留 `config/protected_rules.yaml` 即可沿用原有设置。

### 方式二：从源码运行

环境要求：Windows 10 / 11，Python 3.10+。

```powershell
git clone https://github.com/ChitandaMayaka/azur-promilia-kibo-organizer.git
cd azur-promilia-kibo-organizer
pip install -r requirements.txt
python gui.py
```

如需在系统默认浏览器中使用界面（不打开独立桌面窗口），可运行：

```powershell
python gui.py --browser
```

---

## 使用前准备与权限说明

1. **游戏窗口设置**：启动《蓝色星原：旅谣》，使用 **16:9 窗口模式** 或 **16:9 无边框全屏**，进入 **「奇波小屋」** 普通界面（非放生界面）。
2. **关于管理员权限**：
   - 由于《蓝色星原：旅谣》客户端通常以管理员权限运行，Windows 的 UIPI 机制会拦截普通权限进程发出的模拟键鼠输入。
   - **免安装版 `KiboOrganizer.exe`** 已在清单中内置 `requireAdministrator`，双击启动时会直接请求 UAC 授权并以管理员身份运行。
   - **源码运行 `python gui.py`** 同样会自动请求管理员权限启动；如仅需离线查看报告或开发调试，可附加 `--no-admin` 参数跳过提权（`python gui.py --no-admin`）。使用命令行 `main.py` 时请以管理员身份打开终端。
3. **执行流程**：
   - 在 **整理工作台** 点击「开始扫描仓库」；
   - 扫描结束后核对列表，如有需要可单只改为保留或调整策略后重算；
   - 点击「开始半自动勾选放生」，待脚本完成后切回游戏核对已选数量，确认无误后手动点击右下角 **【确认放生】**。

---

## 筛选规则与配置

默认配置下（可在桌面端 **整理策略** 页面或 [config/protected_rules.yaml](config/protected_rules.yaml) 中修改）：

- **始终保留**：闪光 / 异色 / 星彩奇波、已锁定奇波、家园中 / 出战中 / 骑乘中 / 特殊奇波、白名单奇波，以及低置信度复核项。
- **按进化系挑选最佳 + 每阶段保底**：除强制保护的特殊奇波、幻兽与蛋池限定奇波外，同一进化系的不同成长阶段合并评选最佳奇波与潜能训练素材（默认以官方推荐资质为第一优先级，再按总评与六维和比较），并保证每个已拥有的成长阶段至少保留 1 只。
- **潜能训练素材**：
  - 官方推荐属性（游戏雷达图带粉点标记的维度）：保留高于基准且 `≥ A` 的前 3 只；
  - 非推荐属性：保留高于基准且 `≥ S` 的前 2 只；
  - 默认同步覆盖同形态稀有奇波的潜能训练需求。
- **上锁行为**：默认不对保留奇波自动上锁，如需同时上锁可在界面勾选或在命令行传入 `--with-lock`。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `strategy.recommended_fodder_top_k` | `3` | 推荐属性每维保留素材数量 |
| `strategy.recommended_fodder_min_grade` | `A` | 推荐属性素材最低评级（`""` / `B` / `A` / `S` / `SS` / `SSS`） |
| `strategy.non_recommended_fodder_top_k` | `2` | 非推荐属性每维保留素材数量 |
| `strategy.non_recommended_fodder_min_grade` | `S` | 非推荐属性最低评级（设为 `NONE` 可忽略非推荐维） |
| `strategy.fodder_only_highest_tier` | `false` | 设为 `true` 时每维仅保留当前最高评级梯队 |
| `strategy.cover_rare_variant_training` | `true` | 同时覆盖同形态稀有奇波的潜能训练需求 |
| `strategy.exclude_special_from_anchor` | `true` | `特殊奇波` 不参与普通奇波的最佳基准竞争 |
| `strategy.merge_growth_stages` | `true` | 除特殊/幻兽/蛋池奇波外，同一进化系不同成长阶段合并比较资质（每阶段最少留 1 只） |
| `strategy.best_ranking_mode` | `recommended_first` | 最佳资质排序依据：`recommended_first`（推荐资质优先）、`total_score`（总评优先）或 `six_dim_sum`（六维和优先） |
| `strategy.auto_lock_kept_kibos` | `false` | 执行时是否为保留奇波自动上锁 |
| `strategy.skip_release_boxes` | `[]` | 跳过勾选放生的箱号列表（如 `["01", "02"]`） |
| `whitelist.custom_names` | `[]` | 额外加入保护的奇波原名列表 |
| `whitelist.exclude_names` | `[]` | 从默认内置白名单中移除的奇波名列表 |

> 默认内置规则位于 `data/default_rules.yaml`，用户修改保存在 `config/protected_rules.yaml`。版本更新新增内置白名单时会自动合并，不覆盖用户自定义项。

---

## 命令行用法

```powershell
# 全流程：扫描 -> 生成并打开 HTML 报告 -> 确认后自动勾选待放生奇波
python main.py run

# 只读扫描（可用 --max-boxes 限制箱数试跑）
python main.py scan --max-boxes 2

# 修改规则后基于最近一次扫描离线重新计算并更新报告
python main.py plan

# 基于最近一次（或指定目录）扫描结果执行勾选
python main.py execute
python main.py execute --run-dir "runs/20261210_151720"

# 对单张游戏截图进行离线识别测试
python main.py test-image "C:\path\to\screenshot.jpg"
```

---

## 项目结构

```text
azur-promilia-kibo-organizer/
├── gui.py                      # 桌面端入口（pywebview / --browser / --smoke-test）
├── main.py                     # 命令行入口
├── KiboOrganizer.spec          # PyInstaller --onedir 打包配置
├── scripts/build_portable.py   # Windows 免安装版构建与自检脚本
├── ui/                         # 离线前端界面（index.html / styles.css / app.js）
├── config/
│   ├── ui_layout.yaml          # 16:9 归一化区域坐标与识别阈值
│   └── protected_rules.yaml    # 用户策略与白名单配置（首次启动自动生成）
├── data/
│   ├── kibo_catalog.json       # 215 种图鉴奇波基础数据
│   └── default_rules.yaml      # 默认策略与内置保护白名单
├── assets/
│   ├── app_icon.ico            # Windows 可执行文件图标
│   ├── templates/              # 稀有徽章、锁定与放生勾选图标模板
│   └── pixel_icons/            # 奇波像素图标
├── src/
│   ├── paths.py                # 源码与打包环境路径解析
│   ├── rules_store.py          # 规则加载、合并、预设与手动覆写存储
│   ├── app_service.py          # 桌面端与 HTTP 接口共用的业务服务层
│   ├── ui_server.py            # 127.0.0.1 本地 HTTP 服务与令牌校验
│   ├── capture.py              # Win32 DPI 感知窗口查找、权限检测与截屏
│   ├── input_driver.py         # Win32 SendInput 键鼠输入与急停监听
│   ├── models.py               # 数据结构定义
│   ├── catalog_builder.py      # 图鉴与默认白名单构建
│   ├── planner.py              # 分组与保留/放生决策逻辑
│   ├── executor.py             # 全箱扫描与界面勾选执行
│   ├── reporter.py             # 独立 HTML 报告生成
│   └── vision/                 # RapidOCR 封装、物种匹配与界面解析
└── tests/                      # 单元测试与可选截图回归测试
```

---

## 测试与构建

```powershell
# 运行全部离线单元测试
python -m unittest discover -s tests -v

# 如有本地实机截图，可通过环境变量启用截图回归测试
$env:KIBO_TEST_SCREENSHOT_DIR="path\to\screenshots"
python -m unittest discover -s tests -v

# 本地构建 Windows 免安装版（单元测试 -> PyInstaller -> 打包后启动自检 -> ZIP + SHA256）
pip install -r requirements-build.txt
python scripts/build_portable.py --version 0.2.1
```

---

## 许可证与说明

- 本项目采用 [MIT License](LICENSE) 开源。
- 工具仅通过屏幕截图识别与模拟键鼠辅助整理奇波仓库，不读取或修改游戏内存及文件，也不会自动点击最终确认放生；放生前请务必在游戏内自行核对勾选结果。
- 《蓝色星原：旅谣》相关角色、奇波名称、图标与设定版权归原作者（蛮啾网络）所有。
