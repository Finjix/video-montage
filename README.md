# video-montage

批量制作中文口播混剪视频的工作流（Windows 10/11 x64）。把明星口播原片切成连贯的短视频，对齐字幕、加包装和 BGM，输出混剪视频。接 B 面、拼尾板、整片响度和业务素材命名由 gof-package（`D:\project\gof-package`）完成，不在本仓库。

## 准备

运行环境和依赖都用系统级的，不建虚拟环境：

- 64 位 Python 3.13 或更新版本（`python` 在 PATH 中），在仓库根目录装一次依赖：`python -m pip install -r requirements.txt`。
- FFmpeg / FFprobe 装在系统里并加入 PATH。

其余按需准备，不用手动安装：

| 使用功能 | 首次用到时 |
| --- | --- |
| 字幕动画包装 | 只下载实际用到的动画大表（校验 SHA-256） |
| 语音识别 | 把 PyTorch 2.11.0 和 `requirements/asr.txt`（Transformers 4.57.6、qwen-asr 0.0.6 等）装进系统 Python，并下载 `Qwen/Qwen3-ASR-1.7B`、`Qwen/Qwen3-ForcedAligner-0.6B` 两个模型（校验 SHA-256） |

- 第一次 `prepare` 大约下载 10 GB（PyTorch 和两个模型），需要 30–60 分钟。
- 检测到支持 CUDA 12.8 的 NVIDIA 驱动时装 CUDA 版 PyTorch，否则装 CPU 版；CUDA 运行失败自动回退 CPU。`VIDEO_MONTAGE_DEVICE=cpu` 可强制用 CPU。
- 模型优先从 Hugging Face 下载，失败后改用官方 ModelScope 仓库。动画大表从本仓库固定的 GitHub 提交下载。
- 模型和动画大表缓存在仓库根目录的 `runtime-cache/`（不进 Git），环境变量 `VIDEO_MONTAGE_CACHE_DIR` 可改到别处。已缓存的功能可离线运行；`VIDEO_MONTAGE_OFFLINE=1` 明确禁止联网。

`prepare` 在本地用 Qwen3-ASR 识别每条原片，词的时间来自 Qwen3-ForcedAligner；再把每段语音单独识别一遍来校正词的时间，最后把词边界吸附到音频里真实的停顿上。识别结果存在任务的 `catalog/asr.json`，再次 `prepare` 直接复用，`--fresh` 才重新识别。`annotate` 里改过的文字不再调用模型：沿用原识别词的时间，新增的字均分相邻词之间的时间。

## 使用

所有命令都在仓库根目录用 `python -m montage <命令>` 运行：

```
python -m montage --help
python -m montage runtime --feature asr             # 只检查，不下载
python -m montage runtime --feature asr --install   # 提前安装 ASR 依赖并下载模型
python -m montage init --work-order 工单.json
python -m montage prepare --job-dir <job_dir>
python -m montage package --job-dir <job_dir>
```
命令结果输出到 stdout，准备和下载进度输出到 stderr。退出码 `0` 表示成功，`2` 表示输入或剪辑规则错误，`3` 表示运行时故障。下载失败时先解决提示里的网络、空间或权限问题，再运行原命令；下载好的文件会复用，没下载完的文件不会当作有效资源。

## 混剪工作流

依次执行 `init` → `prepare` → `annotate` → `routes` → `check` → `render` → `package`。`routes` 列出可剪的片段和通过机检的衔接，AI 判断衔接是否通顺，再用 `routes --joins` 生成整批计划。开工前核对原片、明星、名牌、文字钉、免责声明、BGM 和视频数量。

`package` 把包装好的混剪视频以 `<plan_id>.mp4` 写入任务的输出目录，之后交给 gof-package 接 B 面、拼尾板和命名。

- 完整步骤、和用户确认的内容、默认处理和规则见 [.claude/skills/video-montage/SKILL.md](.claude/skills/video-montage/SKILL.md)。
- 命令和工单、标注、计划的格式见 [docs/workflow.md](docs/workflow.md)；剪辑见 [docs/editing.md](docs/editing.md)；包装和 BGM 见 [docs/packaging.md](docs/packaging.md)。
- 任务目录：`init` 在 `<output_root>/自动化混剪_YYYYMMDD_HHMMSS/temp` 建立任务目录（`output_root` 默认是桌面），原片、中间文件和输出视频都不放进仓库。
- 资源都在 `assets/`：包装字体、花字、动画参数、名牌、人脸检测模型、文字库 `text-library.json`，以及下载清单 `runtime.json`。

## 开发与验证

测试和验证工具都在 `dev/`。`python dev/run_tests.py` 运行不需要模型的回归测试。`dev/check_download_manifest.py` 核对远端模型文件和动画大表与 `assets/runtime.json` 一致。`dev/smoke/e2e.py` 用本地 `.素材` 跑三条视频的端到端验证，输出放在仓库外的临时目录。验证记录见 [dev/VALIDATION.md](dev/VALIDATION.md)。
