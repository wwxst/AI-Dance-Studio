# P2 第一批：通用视频归一化、音乐时间线与安全下载基础
基线 8f29873。研究输入：docs/research/2026-12-03-render-engine.md、asset-engine.md、workflow-engine.md。新增render.py通用视频处理、download.py下载边界、媒体与下载测试、GitHub Actions跨平台CI。
## 媒体处理
- 对原始模型视频独立探测实际主视频流；不信任文件扩展名。限制输入500MiB、最长30秒、编码画面尺寸最多8192x8192/40MP、SAR 1/4至4及显示宽度上限。附加封面图不算视频流。
- FFmpeg默认自动应用显示矩阵旋转；先清零PTS，再按SAR转换方形像素，执行contain或cover，最终720x1280、30fps、H264/yuv420p。fps滤镜做重采样，不是AI插帧。VFR会被转成CFR，源音轨不隐式保留。
- 先生成仅视频的规范化临时MP4，再以其实际帧数/30作为最终时长。可选音乐先按music_source_start_ms裁切、PTS归零、music_delay_ms延迟、短音频补静音、长音频裁切，AAC 48kHz；不循环，不拉长视频。无音乐则静音输出。
- 成品严格检查主视频流、尺寸、编码、SAR、像素格式、帧率、帧数和时长，音轨最多一条且AAC，完整解码后才原子发布。保留来源元数据默认映射，不主动去掉供应商元数据/水印；画面水印不修改。
- 时长依赖视频流实际解码与帧率归一化结果，30秒为本版限制。对于损坏、极端时间戳、缺少准确时长的边界输入明确失败，不自动修补；尚未测试所有相机/手机封装。
## 下载边界
新增download_to_file：只接受HTTPS、精确host allowlist、443端口、无userinfo/fragment/IP literal；拒绝重定向，必须由provider adapter显式配置CDN域名。Content-Length预检查、流式硬上限、socket操作超时与分块间总时限检查、非空及长度一致校验、SHA256、临时文件fsync、同目录硬链接独占发布；错误时清理part文件，不覆盖已有文件。它不解析URL、不将URL写日志。该下载器尚未接入FakeProvider工作流，P3需按真实供应商CDN allowlist接入。精确域名allowlist不防DNS rebinding/供应商域名被劫持，运行环境仍需网络出口限制；代理环境由urllib默认环境配置影响，真实部署需复核代理策略。当前未发出任何网络请求。
## 自动化验证
新增GitHub Actions：Ubuntu/Windows/macOS × Python3.12/3.13，安装FFmpeg，执行tests/engine。当前分支原先无Actions workflow；这次提交后等6个job实际运行。此前历史测试报告并非GitHub CI证据。
新增测试：VFR+显示矩阵旋转+非方形SAR+真正奇数尺寸；contain/cover；原音轨不隐式保留；音乐源偏移、延迟、短音频补静音；越界音乐参数；损坏视频；下载主机/协议/凭据/端口/重定向拒绝、长度不匹配、超限、文件不覆盖和SHA256。下载测试用内存FakeResponse，无真实互联网请求。
## 限制
真实模型输出未验证；尚无供应商下载域名；没有实现并发下载、续传/Range、对象存储上传、实际网络重试、结果链接刷新、真实费用及上传删除。VFR/旋转/SAR测试由合成视频构造，需在CI中验证各平台FFmpeg build行为。无GPU、无付费API、无用户素材上传。P2尚未完成，下一批需查看6个CI结果，修复平台差异，再做文件/数据库故障注入和资产生命周期。
