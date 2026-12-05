# DE1 — DanceEnhance 基础视频分析与处理

日期：2026-12-05  
状态：代码已提交；六平台 CI 全部成功。没有接入模型、GPU 或云服务。

## 本批次交付

新增独立模块 \`ai_dance_studio.danceenhance\`，提供：

- FFprobe 本地媒体探测：容器时长、尺寸、编码、像素格式、帧率、帧数、音轨数量和旋转信息；
- FFmpeg 有界抽帧，使用 OpenCV 计算抽样帧亮度、亮度标准差、Laplacian 方差、高频残差和相邻抽样帧差；
- JSON 质量报告，逐项解释指标局限；
- 保守的 FFmpeg 处理：可选空间降噪、轻量亮度/对比度/饱和度调整、H.264/AAC 输出；
- 输入只读、输出不覆盖已有文件、输出时长和音轨数量校验、完整解码校验及 SHA-256；
- 原片与处理后视频的 PNG 对比图；
- \`dance-enhance analyze\` 与 \`dance-enhance enhance\` 命令。

## 技术与运行边界

- Python 为主语言；FFmpeg 负责解码/编码，OpenCV 负责采样分析。
- DE1 使用 CPU，不导入 PyTorch、不使用 CUDA、不要求本地 GPU。
- OpenCV 为可选依赖：\`pip install -e ".[enhance]" \`。
- FFmpeg 与 FFprobe 必须预先安装并位于 PATH。
- 输入限制：500 MiB、120 秒、单主视频流、最大 8192 边长和 4000 万像素。
- 抽帧限制：0.1–10 fps、最多 120 帧、分析图像最大边长 640 像素。
- 输出：MP4/H.264，保留原有音轨数量并转 AAC；最大 500 MiB。
- 不改变输入文件，不删除来源标识或元数据，不做检测规避。

## 使用

安装：

\`\`\`bash
pip install -e ".[enhance]"
\`\`\`

检查环境：

\`\`\`bash
ffmpeg -version
ffprobe -version
\`\`\`

分析：

\`\`\`bash
dance-enhance analyze input.mp4 --report analysis.json
\`\`\`

保守增强（默认不启用降噪或色彩变化，只重新编码）：

\`\`\`bash
dance-enhance enhance input.mp4 output.mp4 --denoise-strength 0.8 --brightness 0.01 --contrast 1.02 --comparison-sheet comparison.png
\`\`\`

DE1 的降噪只启用 hqdn3d 空间分量，时间降噪设为 0，避免第一版对快速舞蹈动作引入额外拖影。参数不是“自动修复保证”，必须对具体素材先分析、再小样比较。

## 指标解释

- 全局亮度差异可能来自灯光或场景变化，不等于闪烁检测结论；
- 相邻抽样帧差包含真实舞蹈运动，不是瑕疵分数；
- Laplacian 方差受分辨率和内容影响；
- 高频残差包含真实纹理和边缘，不是纯噪声测量。

本批次只建立可重复的分析与处理闭环，不声称已解决 AI 人脸漂移、时序一致性或手脚畸形。这些属于后续 DE2/DE3 的验证范围。

## 验收

新增测试覆盖：媒体探测、指标报告、采样边界、源文件不变、音轨保留/静音输入、输出不覆盖、参数边界、对比图、CLI JSON 和损坏输入拒绝。

本报告撰写时 CI 尚未完成，因此不宣称测试已通过。真实 Wan2.2 样本效果尚未验证。

## 六平台 CI 验收结果

GitHub Actions： [Engine CI #47495618770](https://github.com/wwxst/AI-Dance-Studio/actions/runs/47495618770)

| 平台 | Python 3.12 | Python 3.13 |
|---|---:|---:|
| Ubuntu | 217 passed | 217 passed |
| macOS | 217 passed | 217 passed |
| Windows | 214 passed, 3 skipped | 214 passed, 3 skipped |

六个 job 均为 success，没有测试失败。Windows 的 3 项跳过保留为跳过，不计入通过数。

## 真实素材验收边界

以上 CI 使用自动生成的合成视频，证明代码链路、参数校验、文件保护、音轨保留、输出解码和 CLI 可用；它不证明真实 Wan2.2 舞蹈视频的画质一定改善。进入 DE2 前，仍需使用获得授权的真实舞蹈短视频进行原片/处理版人工对照。
