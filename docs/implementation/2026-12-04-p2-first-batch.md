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


## 复核补充（2026-12-04）
- 修正音乐延迟后的静音补齐：先按视频剩余时长裁切音乐，再做adelay，最后用apad=whole_dur补足；若在adelay之后直接按时间戳atrim，FFmpeg 7.1.5出现音频流短于视频的情况。新链路通过解码后采样起点检查，延迟约300ms，输出音轨时长与视频相符。
- 旋转测试改为真正写入MP4 Display Matrix（-display_rotation），此前仅设置rotate metadata未在该测试素材中产生可读旋转矩阵，不能算验证旋转。
- 测试图案源改为testsrc，实际编码尺寸为361x641奇数尺寸，而不是testsrc2自动规整后的360x640。
- 将仓库当前版本的render.py、download.py、test_p2_media.py逐文件复制到隔离测试目录，Git blob SHA分别与远端完全一致；Python 3.13.5、FFmpeg/FFprobe 7.1.5，执行`python -m pytest -q tests/engine/test_p2_media.py`，21 passed in 8.58s。该数字只覆盖P2新测试，不代表P0/P1全量测试。
- GitHub Actions workflow文件已在功能分支，但截至本次检查，GitHub没有返回该分支对应的push workflow run；因此六平台CI尚未验证。未创建PR、未合并main。需确认仓库Actions设置或在PR/默认分支流程中触发后再关闭跨平台验收。


## P2 第二批实施计划（本批开发中，集成测试待执行）
- 新增本地文件/SQLite核对：只清理超过保留期的`.part`、`pending.mp4`、`.render-*`临时物，以及数据库无记录的孤儿任务目录；不自动删除任何已登记输入、原始视频或成品。
- 对数据库中已登记的raw/output文件做SHA-256核对，报告缺失/篡改，不擅自重新生成或改写任务状态。`Workflow.enqueue`与存储核对共用调度器排他锁，避免清理正在写入的任务目录。
- 增加进程硬退出实验：enqueue复制完成但DB提交前、raw文件原子改名但artifact行提交前、任务/产物事务提交后。目标是证明孤儿目录可回收、未入库原始文件可由原模拟任务重新生成、已提交结果可恢复，且远端模拟请求不增加。
- CLI增加`storage-reconcile ROOT --grace-seconds N`。只做本地文件核对，不发起网络或模型请求。


## macOS FFmpeg 兼容性修复（2026-12-04）
- GitHub Actions 第 5 次运行中，Ubuntu Python 3.12/3.13、macOS Python 3.12 已通过；macOS Python 3.13 的 78 项测试中 77 项通过，唯一失败为音乐混音 FFmpeg 子进程执行 `apad=whole_dur=...` 超过 300 秒。该失败是实际兼容性问题，不能当作偶发网络错误忽略。
- 改为 `adelay + apad` 生成延迟后的音乐与尾部静音，使用有限的视频流配合 FFmpeg `-shortest` 结束输出。这样让视频帧数作为最终时长权威，不依赖不同 FFmpeg 构建对 `apad=whole_dur` 时间戳的处理。补充测试检查成品末尾确实是静音，且此前已有的音频起点延迟检查仍保留。
- 本修复尚待新的六平台 Actions 运行验证；不能仅凭 Linux 本地 FFmpeg 7.1.5 通过就宣布跨平台完成。


## 有限音频时间线修订（2026-12-04）
- macOS Python 3.12/3.13 对 `apad + -shortest` 同样在音乐测试中卡住超过300秒，证明上一版修复不成立，不能保留。
- 彻底移除无限补音和`-shortest`。改用有限时长的`anullsrc`作为静音底轨，将裁切后的音乐延迟后与静音轨`amix(duration=first,normalize=0)`混合；静音底轨时长就是规范化视频的帧数/30。输出统一AAC立体声48kHz，音乐长短都不会改变视频时长。
- 本地FFmpeg 7.1.5合成实验：3.166667秒视频、1.5秒音乐、源偏移250ms、成片延迟300ms；输出视频3.166667秒、音频3.166000秒，解码后音乐起点300.1ms、尾部静音，耗时约0.15秒。此为本地单平台验证，跨平台仍待CI。


## 本地媒体探测的网络隔离（2026-12-04）
- ffprobe 也显式限制`file,pipe`协议。用户导入的媒体可能实际是HLS播放列表，不能让探测器跟随其中的HTTP URL访问外网或内网。
- 新增HLS恶意清单测试，断言ffprobe因HTTP协议不在allowlist而拒绝；不启动HTTP服务、不产生网络请求。


## P2 第二批故障注入补充（2026-12-04）
- 增加磁盘写满模拟：输入只写入部分字节后抛出ENOSPC，确认没有创建SQLite任务/远端请求，孤儿目录可由存储核对清除。
- 增加成品文件原子改名后、SQLite artifact记录提交前的硬进程退出；重启后只重跑本地渲染，最终成功且FakeProvider提交次数仍为1。
- 以上新增测试需随最新分支提交重新执行六平台CI后才算验收。
