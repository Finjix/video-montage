# video-montage

批量制作中文口播混剪视频的工作流（Windows 10/11 x64）。明星口播 A 面由脚本切片、对齐字幕、加包装和 BGM；每条成片再接一条完整的 B 面素材和尾板，均衡响度后按业务素材名交付。

## 准备

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```
需要 64 位 Python 3.13 或更新版本。其余依赖在首次用到时自动下载并校验 SHA-256，不用手动安装：

| 使用功能 | 自动准备 |
| --- | --- |
| 素材分析、渲染、BGM 处理、字幕动画包装 | FFmpeg/FFprobe 9.0.2；只下载实际用到的动画大表 |
| 识别、校正文字重新对齐 | PyTorch 2.11.0、Transformers 4.57.6、qwen-asr 0.0.6（装进 `.venv`），以及 `Qwen/Qwen3-ASR-1.7B`、`Qwen/Qwen3-ForcedAligner-0.6B` 两个模型 |

- 第一次 `prepare` 大约下载 10 GB（PyTorch 和两个模型），需要 30–60 分钟。
- ASR 依赖按 `requirements/asr-*.txt` 的锁定版本和哈希安装：检测到支持 CUDA 12.8 的 NVIDIA 驱动时装 CUDA 版，否则装 CPU 版；CUDA 运行失败自动回退 CPU。`VIDEO_MONTAGE_DEVICE=cpu` 可强制用 CPU。
- 模型优先从 Hugging Face 下载，失败后改用官方 ModelScope 仓库，两个来源都要通过锁定的文件校验。动画大表从本仓库固定的 GitHub 提交下载。
- FFmpeg、模型和动画大表缓存在仓库根目录的 `runtime-cache/`（不进 Git），环境变量 `VIDEO_MONTAGE_CACHE_DIR` 可改到别处。已缓存的功能可离线运行；`VIDEO_MONTAGE_OFFLINE=1` 明确禁止联网。

## 使用

所有命令都在仓库根目录用 `.venv\Scripts\python -m montage <命令>` 运行：

```
.venv\Scripts\python -m montage --help
.venv\Scripts\python -m montage runtime --feature asr             # 只检查，不下载
.venv\Scripts\python -m montage runtime --feature asr --install   # 提前下载 ASR 依赖和模型
.venv\Scripts\python -m montage init --work-order 工单.json
.venv\Scripts\python -m montage prepare --job-dir <job_dir>
.venv\Scripts\python -m montage deliver --job-dir <job_dir> --config delivery.json --check-only
```
命令结果输出到 stdout，准备和下载进度输出到 stderr。退出码 `0` 表示成功，`2` 表示输入或剪辑规则错误，`3` 表示运行时故障。下载失败时先解决提示里的网络、空间或权限问题，再运行原命令；下载好的文件会复用，没下载完的文件不会当作有效资源。

## 混剪工作流

明星口播 A 面依次执行 `init` → `prepare` → `annotate` → `routes` → `check` → `render` → `package`。`routes` 列出可剪的片段和通过机检的衔接，AI 判断衔接是否通顺，再用 `routes --joins` 生成整批计划。开工前核对 A 面原片、明星、名牌、文字钉、免责声明和 BGM，并确认 B 面配比、横竖版尾板、成片数量和命名。

新任务的包装 A 面暂存在 `temp/packaged/`。已有包装 A 面可以直接从 `deliver` 开始。每条成片在 A 面结束后接一条完整的独立 B 面素材，再接指定尾板。三段分别均衡响度，整片固定按 −12 LUFS 输出。通过接缝和音频检查后，以业务素材名写入指定的成片目录。可以按成片逐条编号，也可以让同一 A 面的多个 B 版本共号。

- 完整步骤、和用户确认的内容、默认处理和规则见 [.claude/skills/video-montage/SKILL.md](.claude/skills/video-montage/SKILL.md)。
- 命令和工单、标注、计划的格式见 [docs/workflow.md](docs/workflow.md)；剪辑见 [docs/editing.md](docs/editing.md)；包装和 BGM 见 [docs/packaging.md](docs/packaging.md)；B 面选材、命名和交付见 [docs/delivery.md](docs/delivery.md)。
- 任务目录：`init` 在 `<output_root>/自动化混剪_YYYYMMDD_HHMMSS/temp` 建立任务目录（`output_root` 默认是桌面），原片、中间文件和成片都不放进仓库。
- 资源都在 `assets/`：包装字体、花字、动画参数、名牌、人脸检测模型、文字库 `text-library.json`，以及下载清单 `runtime.json`。

## 开发与验证

测试和验证工具都在 `dev/`。`.venv\Scripts\python dev/run_tests.py` 运行不需要模型的回归测试。`dev/check_download_manifest.py` 核对远端模型文件和 FFmpeg 压缩包与 `assets/runtime.json` 一致。`dev/smoke/e2e.py` 用本地 `.素材` 跑三条视频的端到端验证，输出放在仓库外的临时目录。验证记录见 [dev/VALIDATION.md](dev/VALIDATION.md)。
