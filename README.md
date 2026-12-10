# 《蓝色星原：旅谣》基于视觉的奇波自动整理工具 (`azur-promilia-kibo-organizer`)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/)
[![Platform: Windows](https://img.shields.io/badge/platform-Windows-lightgrey.svg)](https://www.microsoft.com/windows)

基于屏幕视觉识别（OpenCV + 离线 `RapidOCR` + 物种知识库）的**《蓝色星原：旅谣》奇波小屋自动整理工具**，提供**现代桌面图形界面（`pywebview`）**与命令行双模式。  
采用 **「全箱只读扫描（含放生模式家园/出战状态预扫） → 离线全局决策与可视化审核微调 → 半自动勾选待放生奇波（停在确认放生前）」** 的零误放安全架构，支持 `1280×720` 至 `3840×2160`（4K）等标准 16:9 分辨率。

---

## 桌面界面预览

### 1. 整理工作台（扫描 → 可视化审核微调 → 半自动勾选放生）
支持 KPI 快捷筛选、箱号/关键字检索、六维 `★` 官方推荐属性标记、以及单只一键「改为保留 / 加入白名单」：

![整理工作台](docs/screenshots/workbench.png)

### 2. 整理策略配置（方案 1~4 预设 + 实时预览影响 + 20 箱跳过矩阵）
任意调整评级门槛、陪练名额、最高梯队开关或跳过箱号，都会基于最近扫描数据**实时预览放生数量变化**：

![整理策略配置](docs/screenshots/strategy.png)

### 3. 保护白名单图鉴（215 只奇波像素图标可视化检索）
内置幻兽、角色剧情专属、蛋池限定三类白名单，支持按中文名/进化系/ID 检索并一键增删自定义保护：

![保护白名单图鉴](docs/screenshots/whitelist.png)

---

## 核心规则与安全机制

1. **绝对不放生稀有与限定奇波（即使未上锁也会强制保留）**：
   - **四重稀有形态识别**：详情页右上徽章区（异色 / 星彩 / 闪光模板匹配 + 未知彩色徽章保底检测）+ 名称前缀（异色 / 星彩）+ 闪光炫彩因子槽检测。
   - **可编辑保护白名单**（[config/protected_rules.yaml](config/protected_rules.yaml)）：默认内置全部**幻兽**（`rare_tier >= 8`：柯瑞夏、阿玛尔蒂亚、玉鳞玄龙、星云伊欧、绒心布里尼、丝绒）、**角色好感 / 主线专属奇波**（乌尔、帕莫拉、洛伊莱、盖娅、拱拱等 14 只）、以及**无法大世界星结的御三家与蛋池限定奇波全进化链**（含青华幼狐、炽龙仔、宝蓝雏龙、雪球、鹰嘴兽、导电螳等 28 只），且默认规则（`data/default_rules.yaml`）与用户配置解耦，升级版本自动获取新内置保护且不覆盖自定义名单。
   - **改名防误判 + 像素精灵消歧**：结合**专属技能名（212/215 全局唯一、玩家不可改名）**、名称与像素精灵模板匹配，玩家自定义改名仍可精确识别物种与成长阶段。
   - **放生模式快速预扫**：扫描前先以只读方式进入放生界面快速识别全部箱子的 **「家园中 / 出战中 / 骑乘中 / 特殊奇波」** 状态标签并自动保护。
   - **保守兜底（Fail-Safe）**：任何物种或六维识别置信度不足的奇波一律转入 `REVIEW`（人工复核），绝不自动放生；单只手动覆写同样严禁对稀有 / 白名单 / 已锁 / 家园出战 / 复核奇波强制放生。

2. **同种至少保留一只，不同成长阶段视为不同奇波**：
   - 精确按 `pet_id`（区分成长阶段，如 `岩甲蜥` / `穿甲蜥` / `钻山蜥` 各自独立分组）比较，每组至少保留 1 只。

3. **资质最佳 + 可配置潜能训练陪练筛选（默认方案 2）**：
   - 每组选出综合资质最佳奇波作为基准保留（`特殊奇波` 独立保护，默认不抢占同种普通奇波的基准位）。
   - 默认同步覆盖同形态稀有奇波（闪光 / 异色 / 星彩）的潜能训练需求，避免误放给稀有奇波用的高维陪练。
   - **默认方案 2（实战推荐）**：
     - 官方推荐属性（游戏雷达图带粉点赞的 1~2 维）：保留高于目标且 `≥ A` 的 **Top-3**；
     - 非推荐属性（其余维度）：保留高于目标且 `≥ S` 的 **Top-2**；
     - 所有评级门槛、名额、是否仅留最高梯队等均可在桌面 UI 或 [config/protected_rules.yaml](config/protected_rules.yaml) 中一键调整（内置方案 1~4 预设）。

4. **安全半自动执行与多层实时核验**：
   - **默认不对保留奇波自动上锁**（尊重玩家手动锁定习惯；如需同时上锁可在 UI 勾选或命令行传 `--with-lock`）。
   - **点击前 + 点击后实时双重校验**：基于 4K 校准模板识别格子金锁与圆形 `(-)` 勾选状态，点击前后校验槽位图像 pHash、右侧详情总评 / 物种 / 锁定 / 稀有徽章，并结合游戏右下角 `已选：N` 计数做逐格与逐箱对账；一旦检测到任何异常立即取消勾选并中止。
   - **绝不自动点击【确认放生】**：停在放生确认界面，由玩家核对无误后手动点击最终确认。
   - **自动避让与随时急停**：桌面版开始扫描或勾选时自动最小化避免遮挡游戏，完成后自动恢复；运行期间随时按 **`F12`** 或将鼠标甩至屏幕左上角即可立即中止。

---

## 环境要求与安装

- 操作系统：Windows 10 / 11
- Python：3.10+

```powershell
git clone https://github.com/ChitandaMayaka/azur-promilia-kibo-organizer.git
cd azur-promilia-kibo-organizer
pip install -r requirements.txt
```

---

## 快速使用

### 1. 前置准备
- 启动《蓝色星原：旅谣》，**建议使用 16:9 窗口模式或 16:9 无边框全屏**（如 `1920×1080` / `2560×1440` / `3840×2160`）。
- 进入 **「奇波小屋」** 主界面（普通模式，非放生模式）。
- **管理员权限提示**：若游戏以管理员权限运行，请点击桌面版顶部的 **「以管理员重启」** 按钮（或右键以管理员身份运行终端），否则 Windows 会拦截模拟点击。

### 2. 启动桌面图形界面（推荐）
```powershell
python gui.py
```
- 如需使用系统默认浏览器访问（不打开桌面窗体），可加 `--browser` 参数：`python gui.py --browser`。
- 流程：在 **🏠 整理工作台** 点击「开始扫描仓库」 → 在表格内审核并可单只「改为保留 / 物种加白名单」 → 点击「开始半自动勾选放生」 → 切回游戏核对无误后手动点击右下角黄色 **【确认放生】**。

### 3. 命令行模式（CLI）
```powershell
# 一键全流程：全箱扫描 -> 打开 report.html 审核 -> 半自动勾选放生（停在确认放生前）
python main.py run

# 离线测试单张游戏截图的视觉识别效果（检查当前分辨率适配）
python main.py test-image "C:\path\to\screenshot.jpg"

# 只扫描并生成审计报告（100% 只读，可先用 --max-boxes 2 小范围试跑）
python main.py scan --max-boxes 2

# 修改 config/protected_rules.yaml 后无需重扫，秒级重算决策并刷新 report.html
python main.py plan

# 基于最新一次（或指定目录）扫描结果执行半自动勾选放生
python main.py execute
python main.py execute --run-dir "runs/20261210_151720"
```

---

## 自定义白名单与策略

既可直接在桌面版的 **⚙️ 整理策略** 与 **🛡️ 保护白名单** 页面可视化修改，也可直接编辑 [config/protected_rules.yaml](config/protected_rules.yaml)：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `strategy.recommended_fodder_top_k` | `3` | 官方推荐属性每维保留陪练名额 |
| `strategy.recommended_fodder_min_grade` | `A` | 推荐属性陪练最低评级（`""`/B/A/S/SS/SSS） |
| `strategy.non_recommended_fodder_top_k` | `2` | 非推荐属性每维保留陪练名额 |
| `strategy.non_recommended_fodder_min_grade` | `S` | 非推荐属性最低评级（设为 `NONE` 可忽略非推荐维） |
| `strategy.fodder_only_highest_tier` | `false` | `true` 时每维仅保留当前最高评级梯队 |
| `strategy.cover_rare_variant_training` | `true` | 同步覆盖同形态稀有奇波（闪/异/星）的陪练需求 |
| `strategy.exclude_special_from_anchor` | `true` | `特殊奇波` 不抢占同种普通奇波的「资质最佳」基准 |
| `strategy.best_ranking_mode` | `total_score` | 最佳资质排序依据：`total_score`（总评）或 `six_dim_sum`（六维和） |
| `strategy.auto_lock_kept_kibos` | `false` | 是否自动为保留奇波上锁 |
| `strategy.skip_release_boxes` | `[]` | 跳过勾选放生的箱号列表（例如 `["01"]`） |
| `whitelist.custom_names` | `[]` | 自定义额外无条件保护的奇波原名（如 `- 小雪狼`） |
| `whitelist.exclude_names` | `[]` | 手动从默认白名单中排除的奇波名 |

---

## 目录结构

```text
azur-promilia-kibo-organizer/
├── gui.py                      # 桌面图形界面入口（pywebview + 自动最小化/浏览器降级）
├── main.py                     # CLI 命令行入口（run / scan / plan / execute / test-image）
├── ui/                         # 现代浅色离线 Web UI（index.html / styles.css / app.js）
├── config/
│   ├── protected_rules.yaml    # 用户可编辑策略配置与保护白名单
│   └── ui_layout.yaml          # 16:9 归一化 UI 坐标与视觉阈值
├── data/
│   ├── kibo_catalog.json       # 215 种图鉴奇波知识库（物种/阶段/专属技能/推荐属性）
│   └── default_rules.yaml      # 随版本分发的默认规则与内置白名单（升级不覆盖用户配置）
├── assets/
│   ├── templates/              # 稀有徽章、锁图标与放生勾选 (-) 图标模板
│   └── pixel_icons/            # 奇波像素图标（用于 OCR 消歧与白名单图鉴展示）
├── docs/screenshots/           # README 功能截图
├── src/
│   ├── paths.py                # 源码与绿色便携版统一路径解析
│   ├── rules_store.py          # 默认/用户规则合并、方案预设、校验与手动覆写存取
│   ├── app_service.py          # 线程安全桌面后端服务层（供 UI/API 调用）
│   ├── ui_server.py            # 127.0.0.1 本地回环 HTTP 服务与 CSRF 防护
│   ├── capture.py              # Win32 DPI 感知窗口定位、权限诊断与高速截屏
│   ├── input_driver.py         # Win32 SendInput 键鼠驱动与 F12/左上角急停
│   ├── models.py               # 数据模型（KiboRecord / DecisionItem）
│   ├── catalog_builder.py      # 物种知识库与默认白名单构建器
│   ├── planner.py              # 全局整理决策引擎（支持单只手动覆写）
│   ├── executor.py             # 全箱扫描与安全半自动执行器（支持进度事件与取消）
│   ├── reporter.py             # 可视化 HTML 审计报告生成器
│   └── vision/
│       ├── ocr_engine.py       # RapidOCR 离线识别封装（适配 720p~4K）
│       ├── species_matcher.py  # 专属技能 + 名称 + 像素精灵多路物种匹配
│       └── parser.py           # 奇波小屋界面、六维雷达、稀有/状态/锁识别
└── tests/
    ├── test_planner.py         # 决策与白名单单元测试
    ├── test_app_service.py     # 路径、规则合并、手动覆写与服务层单元测试
    ├── test_ui_server.py       # 本地 HTTP 路由、CSRF 令牌与路径安全单元测试
    └── test_vision_screenshots.py # 实机截图视觉回归测试（可选环境变量启用）
```

---

## 运行单元测试

```powershell
# 运行全部离线单元测试（不依赖本地游戏截图）
python -m unittest discover -s tests -v

# 如本地备有实机测试截图，可通过环境变量启用视觉回归测试
$env:KIBO_TEST_SCREENSHOT_DIR="path\to\screenshots"
python -m unittest discover -s tests -v
```

---

## 许可与免责声明

- 本项目基于 [MIT License](LICENSE) 开源。
- 本项目仅通过屏幕图像读取与模拟键鼠辅助整理仓库，不读取或修改游戏内存及客户端文件，且**绝不自动点击最终确认放生**；请在确认放生前务必自行核对游戏内勾选结果与审计报告。
- 《蓝色星原：旅谣》相关名称、图标与游戏设定版权归原作者（蛮啾网络）所有。
