# 流韵 2.1 GPU 运行与复测

本页记录 2.1 引入 GPU 支持时的设备对照。后续按键与语境优化见[当前验证记录](validation-current.md)。

测试使用 Qwen2.5 0.5B，本机 GGUF 直接载入 RTX 3050 Laptop GPU。控制台顶栏显示 **GPU · CUDA** 时，整词评分使用显卡，主机推理线程为 1。输入分段、词典查找、图谱与候选展示仍由 CPU 负责。切换设备不需要重新部署小狼毫。

## 本机结果

Windows 的进程计数器在切换后两次测到 522.7 MiB 独立显存。未产生新输入事件的 12 秒内，正式后台消耗 0.422 秒 CPU 时间，在 12 个逻辑处理器上折合整机 CPU 约 0.29%。这只是短时采样，其他应用和电源策略会影响结果。

48 句同码样例，每轮 252 键。小狼毫 0.18.0 的独立 DLL，最小方案，雾凇公开字表与基础词库。模型使用同一份 Qwen2.5 0.5B 权重。按键 P95 统计到读回候选为止，不含实际窗口绘制。CPU 时间来自模型子进程，在模型加载后到最后一次空格之间累计，含轮询与上文准备。多核线程的时间相加，可以超过实际经过的时间。

| 运行方式 | 键间隔 | 首选正确 | 评分进程 CPU 时间 | 按键 P95 |
|---|---:|---:|---:|---:|
| CPU 四线程 | 60 ms | 46/48 | 42.73 s | 3.04 ms |
| CUDA 单主机线程 | 60 ms | 46/48 | 2.08 s | 3.95 ms |
| CPU 四线程 | 100 ms | 46/48 | 57.55 s | 2.66 ms |
| CUDA 单主机线程 | 100 ms | 47/48 | 1.83 s | 2.33 ms |

以上是交替运行的对照。更早的第一轮 CUDA 测试在两个间隔下分别为 46/48 和 47/48，按键 P95 分别为 8.46 ms 和 2.96 ms。60 ms 组的慢键主要集中在每句首键。另测 32 句新编码，CUDA 在两档间隔下都是 29/32。全为手写测试，未测用户日常准确率。快打时仍可能在评分完成前显示原候选。两种运行依赖的版本和数值计算不同，分差接近门槛时排序可能不同。

## 启动与回退

- 保留原 CPU 依赖目录 `.runtime`。GPU 版额外使用项目下 `.runtime-cuda`，本机安装使用 llama-cpp-python 0.3.37 的 Windows x64 cu130 轮子，CPU 使用 0.3.38。两个运行目录均忽略提交。不需修改全局 PATH。
- Windows 启动时检查 NVIDIA 第 0 号设备与本机 Ollama 安装目录下的 CUDA 13 运行库。使用其中的 CUDA 和 cuBLAS 动态库，模型推理由本进程执行。Ollama 的服务不需要启动。CUDA 主上下文未活动时，尝试使用阻塞等待减少 CPU 空转。
- 可用显存低于权重文件大小加 640 MiB、缺少支持的 GPU 运行库、驱动不可用时，启动阶段优先回退 CPU。模型加载抛出可恢复的错误时也会尝试 CPU。后台运行中不会根据其他应用的显存变化自动卸载或切换设备。
- 需要腾出显存时，在控制台本地模型设置中打开“仅使用 CPU 运行”，重启后台或下次登录时生效。取消该项并重启恢复自动选择。保留原 CPU 版本与旧启动快捷方式作为备用，同时只运行一个正式后台。
- 从源码重新配置时，先按[安装说明](setup.md#启用本地整词评分)安装 CPU 依赖。在已安装 NVIDIA 驱动及 Ollama CUDA 13 运行库的 Windows 环境里，按下方命令给项目单独准备 CUDA 轮子。若该目录已存在，无需重复安装。

```powershell
python -m pip install --target .runtime-cuda --only-binary=:all: --no-deps --index-url https://abetlen.github.io/llama-cpp-python/whl/cu130 llama-cpp-python==0.3.37
```

复测可按[验证记录](validation-current.md#如何复测)配置 `$engine` 和 `$env:PYTHONPATH`，运行 `python -B -X utf8 tests/native_replay.py @engine --gguf qwen2.5:0.5b --runs 1 --interval 60`。CPU 对照再加 `--cpu-only`。检查日志的 Device 和 Integrated device，确认实际设备。当时通过了 82 项 Python 测试和 17 项 Lua 回放。
