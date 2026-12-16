# DZ_PK_VINCE_DWAN

本地离线德州扑克**牌局复盘与胜率参考工具**：抓取当前屏幕画面 → 识别手牌/公共牌/底池/跟注金额 → 本地蒙特卡洛胜率与赔率计算 → 结合动态桌风标签，由本机 Ollama `qwen3:8b` 生成简短行动参考建议，并通过 PySide6 无边框置顶浮窗展示。

> 仅供个人离线学习、复盘与理论研究使用。详见文末「合规声明」。

## 核心特性

- **全离线运行**：不读取游戏进程内存、不模拟任何鼠标/键盘操作、不调用任何联网 API；唯一的网络访问是本机回环 `http://127.0.0.1:11434` 上的本地 Ollama 服务。
- **纯 OpenCV 模板匹配**：牌面与数字识别均基于 `TM_CCOEFF_NORMED` 模板匹配 + NMS，无需 Tesseract、onnxruntime 等额外 OCR 运行时，零系统级依赖。
- **本地胜率引擎**：默认 5000 次蒙特卡洛模拟，计算精确胜率、底池赔率、SPR、补牌数（Outs）与牌面纹理；优先使用官方 `eval7`，不可用时自动回退到内置纯 Python 兼容实现 `core/eval7_compat.py`。
- **动态牌桌追踪**：按局统计入池人数、翻前加注/全押频率、筹码变化，输出桌风标签（松凶多人桌 / 紧弱被动桌 / 标准均衡桌 等），会话统计自动落盘。
- **本地大模型生命周期管理**：启动时自动检测/拉起本机 `ollama serve` 并用 `keep_alive="30m"` 预热 `qwen3:8b`；关闭浮窗或程序退出时发送 `keep_alive=0` 卸载模型，并结束由本程序拉起的服务进程，不留僵尸进程；模型不可用时自动回退到本地规则建议。
- **极简置顶浮窗**：半透明无边框窗口，可拖拽，全局 **F2** 触发热键分析。

## 离线架构

```
屏幕画面 (mss 抓屏，仅当前显示器)
        │
        ▼
按 config/regions.json 相对坐标裁剪 5 个区域
        │
        ├─ hole_cards / community_cards ──► OpenCV 模板匹配 ──► 手牌 / 公共牌
        ├─ pot ──────────────────────────► digits/ 模板匹配 ──► 底池金额
        ├─ call ─────────────────────────► digits_btn/ 匹配 ──► 跟注金额
        └─ player_count ─────────────────► 在局人数参考
        │
        ▼
core/equity_engine.py：蒙特卡洛胜率 / 底池赔率 / SPR / Outs
core/table_tracker.py：动态桌风标签 + 会话统计
        │
        ▼
core/ollama_client.py：本机 127.0.0.1:11434 / qwen3:8b（三段式 90 字内建议）
        │
        ▼
ui/overlay_window.py：置顶浮窗展示（日志与数据仅写 runtime_data/）
```

数据流全部在本机内存与本地文件之间完成，所有运行产物（日志、临时裁剪图、会话统计）统一写入 `runtime_data/`。

## 目录结构

```
DZ_PK_VINCE_DWAN/
├── config/
│   ├── settings.json           # 全局设置（采集显示器、模拟次数、Ollama 配置、浮窗等）
│   ├── regions.example.json    # 区域配置示例（相对比例坐标，入库）
│   ├── regions.json            # 本地标定结果（本地生成，不入库）
│   └── preflop_ranges.json     # 翻前起手牌范围（示例占位）
├── core/
│   ├── path_manager.py         # 根目录动态定位、运行时目录与权限管理
│   ├── regions.py              # 5 个区域键名与中文标签
│   ├── screen_capture.py       # mss 抓屏 + 按相对坐标裁剪
│   ├── card_recognizer.py      # 牌面识别 + 数字识别（纯 OpenCV 模板匹配）
│   ├── eval7_compat.py         # 纯 Python 的 eval7 兼容牌力评估器
│   ├── equity_engine.py        # 蒙特卡洛胜率 / 底池赔率 / SPR / Outs
│   ├── table_tracker.py        # 动态牌桌追踪、桌风标签、会话落盘
│   ├── ollama_client.py        # 本地 Ollama 生命周期 + 三段式建议
│   └── __init__.py
├── ui/
│   ├── overlay_window.py       # PySide6 置顶浮窗 + 全局 F2 热键
│   └── __init__.py
├── tools/
│   └── template_cropper.py     # Tkinter 可视化标定工具
├── templates/
│   ├── README_TEMPLATES.md     # 模板命名与目录说明（入库）
│   ├── cards/                  # 公共牌牌面模板（本地生成，*.png 不入库）
│   ├── cards_hole/             # 手牌区牌面模板（本地生成，*.png 不入库）
│   ├── cards_old/              # 旧主题模板备份（不加载，*.png 不入库）
│   ├── digits/                 # 底池数字模板（青白字体，*.png 不入库）
│   └── digits_btn/             # 按钮数字模板（白色描边字体，*.png 不入库）
├── runtime_data/               # 运行产物（本地生成，整目录不入库）
│   ├── logs/                   # 日志 assistant.log
│   ├── captures/               # 每次分析的区域裁剪预览
│   └── sessions/               # 会话/牌桌统计 JSON
├── main.py                     # 入口：浮窗 + 本地模型生命周期
├── run_assistant.bat           # 一键启动（激活 .venv 后运行 main.py）
├── 运行标定工具.bat / 运行抓屏识别.bat
├── requirements.txt
├── .gitignore
└── README.md
```

## 环境要求

- Windows 10/11（其他系统可参考命令自行调整；热键与 `.bat` 面向 Windows）
- Python 3.10+（本机验证版本 Python 3.14，标准库自带 `tkinter`）
- [Ollama](https://ollama.com/)（可选，用于本地 `qwen3:8b` 建议；未安装时自动使用本地规则建议）

## 快速开始

```bash
# 1. 克隆仓库（替换为你的 GitHub 用户名）
git clone https://github.com/<你的用户名>/DZ_PK_VINCE_DWAN.git
cd DZ_PK_VINCE_DWAN

# 2. 创建并激活虚拟环境
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # Linux/macOS

# 3. 安装依赖
pip install -r requirements.txt
```

### 配置本地 Ollama 与 `qwen3:8b`

1. 安装 Ollama 并确保 `ollama` 命令在 PATH 中（默认服务地址 `http://127.0.0.1:11434`）。
2. 拉取并测试模型：

   ```bash
   ollama pull qwen3:8b
   ollama run qwen3:8b "你好"
   ```

3. 本项目的模型参数集中写在 `config/settings.json` 的 `llm` 节，可按需修改：

   ```json
   "llm": {
     "enabled": true,
     "host": "http://127.0.0.1:11434",
     "model": "qwen3:8b",
     "keep_alive": "30m",
     "timeout_sec": 120,
     "load_timeout_sec": 300,
     "temperature": 0.3,
     "num_predict": 180
   }
   ```

   - `host` 仅允许本机回环地址（代码内强制校验，拒绝任何远程地址）。
   - 程序启动时会自动检测 Ollama 服务：未运行则后台拉起 `ollama serve`，随后发送 `keep_alive="30m"` 的空请求预热模型；退出时发送 `keep_alive=0` 卸载模型，并仅终止由本程序拉起的服务进程（若服务原本就在运行则保留）。
   - 提示词内置三段式输出约束：`【建议行动】【数学与牌面】【动态调整】`，总字数控制在 90 字内；自动清理模型思考内容后展示。
   - 无需修改任何联网 API 配置；如希望完全不调用模型，可设 `"enabled": false` 或使用 `python main.py --no-llm`。

## 首次标定（必须，先做）

仓库不包含任何本机截图和模板图片，首次使用需用一张**整屏游戏截图**（需包含手牌、公共牌、底池、跟注按钮/金额等元素）完成区域标定与模板采集：

```bash
python tools/template_cropper.py 路径/到/游戏截图.png
# 或将整屏截图命名为 screenshot.png 放到项目根目录，直接双击 运行标定工具.bat
```

操作流程：

1. **标定 5 个区域**（`hole_cards` 手牌区、`community_cards` 公共牌区、`pot` 底池区、`call` 跟注区、`player_count` 在局人数区）：
   - 在画布上按住左键拖拽框选目标区域；
   - 在顶部「区域」下拉框选择当前框选对应的区域名，点「保存区域」；
   - 依次标定其余区域后，点「导出 regions.json」，写入 `config/regions.json`（相对整张截图的 0~1 比例坐标，换分辨率无需重新标定，只要截图是整屏即可）。
   - 也可复制 `config/regions.example.json` 为 `config/regions.json` 后手动微调。
2. **采集牌面模板**：
   - 框选牌面角标（点数+花色小块），点「保存牌面模板」并输入牌面代码（如 `As`、`Kh`、`Td`）；
   - 公共牌区模板保存到 `templates/cards/`，手牌区（透视尺寸不同）保存到 `templates/cards_hole/`；
   - 多主题/多来源可用 `<牌码>@<标签>.png` 变体命名，程序会自动合并两处目录并按牌码归一。
3. **采集数字模板**：
   - 框选金额中的单个数字（0~9），点「保存数字模板」；
   - 把底池青白字体采到 `templates/digits/`，把按钮/跟注白色描边字体采到 `templates/digits_btn/`；
   - 两套字体不同请勿混用；建议每套 0~9 各采一张、字号一致。

模板命名与目录细节见 [`templates/README_TEMPLATES.md`](templates/README_TEMPLATES.md)。

## 日常使用

### 一键运行浮窗助手

```bash
# 已安装依赖后，直接双击项目根目录的 run_assistant.bat（自动激活 .venv 并运行 main.py）
```

浮窗启动后：

1. 自动检测/拉起本机 Ollama 并预热 `qwen3:8b`（首次约 10~15 秒），状态栏显示就绪提示。
2. 打开游戏并保持窗口最大化，可在浮窗内调整「对手」数量与我方「筹码」（仅用于模拟与 SPR）。
3. 按全局 **F2** 触发一次分析，浮窗显示：
   - 识别到的手牌、公共牌；
   - 精确胜率（5000 次蒙特卡洛）、底池赔率、SPR、补牌数；
   - 动态桌风标签；
   - 本地 `qwen3:8b` 的三段式建议（不可用时显示本地规则建议）。
4. 浮窗可鼠标左键拖拽移动；点击右上角 **✕** 关闭时自动卸载模型并清理自启服务进程。

调试参数：`python main.py --no-llm`（不调用模型）、`--smoke-test 5`（5 秒后自动关闭，用于冒烟验证）。

### 分步自检

```bash
python core/path_manager.py      # 检查根目录定位与运行时目录可写性
python core/screen_capture.py    # 抓屏并按 regions.json 裁剪到 runtime_data/captures/
python core/card_recognizer.py   # 模板匹配识别自检
python core/equity_engine.py     # 胜率引擎自检
python core/ollama_client.py     # 本地 Ollama 生命周期与建议实测
```

### 输出位置

- 运行日志：`runtime_data/logs/assistant.log`
- 会话统计：`runtime_data/sessions/session_<时间>.json`、`latest_session.json`
- 最新区域裁剪预览：`runtime_data/captures/*.png`（每次分析覆盖）

## 依赖说明

- 屏幕采集：`mss`；数值计算：`numpy`；图像与模板匹配：`opencv-python`、`Pillow`（无 OCR 运行时）。
- 浮窗：`PySide6`；本机回环请求：`requests`（仅访问 `127.0.0.1:11434`）。
- 牌力评估：优先官方 `eval7`，若环境无法安装（如缺少预编译轮子与 C++ 构建工具），`core/equity_engine.py` 自动回退到内置 `core/eval7_compat.py`（同接口、纯 Python，牌力比较语义一致，5000 次模拟约 0.1 秒内）。
- `tkinter` 为 Python 标准库组件，Windows 官方安装包默认包含。

## 配置说明

- `config/settings.json`：全局配置——采集显示器、模拟次数、动态桌风大盲与默认筹码/对手数、Ollama 模型与超时、浮窗宽度与热键。
- `config/regions.example.json`：5 个区域的相对坐标示例，入库保留；首次使用复制为 `config/regions.json` 或由标定工具导出。
- `config/preflop_ranges.json`：翻前起手牌范围示例（位置 → 手牌记法列表），可按需扩充。
- `config/regions.json`、`screenshot.png`、`templates/*/*.png`、`runtime_data/` 均为本地生成/校准产物，已在 `.gitignore` 中忽略，不会上传。

## 路径与权限

- 项目根目录在 `core/path_manager.py` 中通过 `Path(__file__).resolve().parent.parent` 动态定位，代码内无任何硬编码个人绝对路径，项目可整体移动。
- 运行产物默认写入项目内 `runtime_data/`，可通过环境变量 `DZ_PK_DATA_DIR` 重定向到其它可写目录。
- 若项目放在受系统 UAC 保护的目录（如 `Program Files`）导致写入被拒绝，程序会给出提示；可选：以管理员身份运行、为项目文件夹授予当前用户完全控制、迁移到用户可写目录，或设置 `DZ_PK_DATA_DIR`。

## 隐私与仓库清洁

`.gitignore` 已忽略：`.venv/`、`venv/`、`__pycache__/`、`*.py[cod]`、`runtime_data/`（日志、临时截图、牌局会话）、`config/regions.json`、`templates/cards/*.png`、`templates/cards_hole/*.png`、`templates/cards_old/*.png`、`templates/digits/*.png`、`templates/digits_btn/*.png`、根目录 `screenshot.png` 及临时文件。仓库中只保留源码、配置示例与文档。

## 合规声明

- 本项目**仅供个人离线学习、牌局复盘与胜率/赔率理论研究**，不提供任何形式的作弊、外挂、自动打牌或破坏游戏公平性的功能。
- 程序**不读取游戏进程内存**、**不注入或修改游戏客户端**、**不模拟键鼠操作或自动执行任何游戏动作**；仅通过操作系统常规截屏获取画面，识别结果与建议仅供使用者自行参考决策。
- 程序**不调用任何联网 API**，大模型推理仅通过本机回环地址访问本地 Ollama（`127.0.0.1:11434`）。
- 使用者应自行遵守所在地区法律法规及所使用软件/平台的服务条款；因使用本项目产生的任何后果由使用者自行承担。
