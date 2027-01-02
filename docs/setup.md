# 试打与安装

[项目首页](../README.md) · [技术方案](architecture.md) · [GPU 配置](gpu.md) · [复测方法](validation-current.md)

在 Windows 10 / 11 使用 64 位 Python 3.10 或以上版本。以下命令都在仓库根目录的 PowerShell 中运行。源码包含控制台构建产物，首次使用无需安装前端工具。小狼毫、雾凇词库、Python 推理依赖和模型权重需要单独准备。

## 只想试打

双击 [preview.cmd](../preview.cmd)，或运行以下命令。

```powershell
python -B -X utf8 core/app.py --preview --open-browser --gguf qwen2.5:0.5b
```

浏览器会打开 [127.0.0.1:18930](http://127.0.0.1:18930)。切换到英文输入模式，在「输入测试」里试打。每组之间点重置。结束时在启动窗口按 Ctrl+C。

- 预览只用项目内的 `.preview`，关闭桌面观察。试打区另用临时库，进程正常退出时清除试打样本。
- 没装模型也能体验选词和纠错。要对照语境排序，先等试打栏显示「整词模型已就绪」。
- 试打区用示例词表和内存请求。桌面输入经过小狼毫、完整词库和文件通信。两者的候选、分词和时延可能不同。

## 启用本地整词评分

**先准备权重。** 若已安装 Ollama，可运行 `ollama pull qwen2.5:0.5b`。仓库也提供 [setup_local_ai.ps1](../scripts/setup_local_ai.ps1)，会在需要时通过 winget 安装 Ollama 并下载模型。已有兼容 GGUF 的用户可以直接把下方的模型名换成文件路径。

**再准备运行依赖。** 以下为验证过的 CPU 依赖。请选择有对应 Windows x64 预编译包的 Python 版本。需要 NVIDIA 加速时，保留 CPU 依赖并参照 [GPU 配置](gpu.md) 加装 CUDA 版本。

```powershell
python -m pip install --target .runtime --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu --only-binary=:all: llama-cpp-python==0.3.38
$env:PYTHONPATH = (Resolve-Path .runtime).Path
```

`preview.cmd` 会自动识别 `.runtime`。手动运行 Python 命令时，在同一个 PowerShell 窗口设置上面的 `PYTHONPATH`。`--gguf` 直接读取本地权重，支持从 Ollama 模型目录解析 `qwen2.5:0.5b` 和 `qwen2.5:1.5b`，推理期间无需启动 Ollama 服务。

## 桌面部署

**先备份** `%APPDATA%\Rime` 和 `%USERPROFILE%\.zrm-flow`，并退出旧版流韵后台。部署脚本会写入正式 Rime 用户目录，自动备份范围只有 `default.custom.yaml`、`double_pinyin.custom.yaml` 和 `weasel.custom.yaml`。已有同名 Lua 文件、图标或自定义词库时尤其要注意。旧版与新版请勿共用升级后的数据库。

1. 安装小狼毫。验证环境使用 0.18.0。缺少雾凇拼音时需要 Git 来下载词库。
2. 运行下面的部署命令。若要让脚本通过 winget 安装小狼毫，追加 `-InstallWeasel`。已有合适的雾凇配置且希望跳过词库下载时，追加 `-SkipRimeIce`。
3. 部署结束后，在小狼毫的方案菜单中选择「流韵双拼」。如果脚本没找到部署器，请从小狼毫托盘菜单重新部署。

```powershell
.\scripts\deploy_rime.ps1
```

脚本检测到 `double_pinyin.schema.yaml` 时会沿用现有方案。它从 `cn_dicts\base.dict.yaml` 编译 `lexicon\zrm.idx`。同目录存在 `ext.dict.yaml` 时，它也参与生成 `guard5.bin`，用于保护三字词。两份索引保存在 `%USERPROFILE%\.zrm-flow` 下。仅有示例词表时，完整词库提供的保护和排序会受限。

## 启动正式后台

准备好上一节的运行依赖后，在仓库根目录启动一个后台实例。

```powershell
$env:PYTHONPATH = (Resolve-Path .runtime).Path
python -B -X utf8 core/app.py --open-browser --gguf qwen2.5:0.5b
```

正式控制台为 [127.0.0.1:18928](http://127.0.0.1:18928)。检查顶栏的模型和设备状态。在普通编辑器切到中文输入模式，试打 `jidjgg`，再试 `suxt␣gssi`。切换「仅使用 CPU 运行」后需重启后台。

未传 `--gguf` 时，启用本地预测会沿用 Ollama 单步预测路径。仓库里的 [普通启动](../scripts/open_app.ps1) 和 [开机启动](../scripts/toggle_autostart.ps1) 脚本默认省略该参数。若已有后台占用当前数据目录，新命令会退出。切换模式前先退出原实例。

## 回退与反馈

退出新版后台，恢复之前备份的两份目录，重新部署小狼毫，再启动相匹配的旧版后台。仅恢复程序文件可能留下新版策略或学习数据。

反馈时给出输入方案、模型和推理设备、可复现的手写编码、实际候选及期望结果即可。若问题是候选窗偶发延迟，注明发生在切窗后、停顿后、空格后还是连续输入途中，比只报平均字速更容易定位。
