# 专题五：Render Engine（渲染引擎）
日期：2026-12-03。首轮研究提案。无产品代码变更。
## 1. 样本证据
本轮实际打开 /mnt/data/CapCut(2).imazingapp，解析 Container/Library/com.lemon.template/my.template/ 下模板7373757372579187976及7637896831220944149的内嵌template.json。
两者画布720×1280、fps30、视频/音频各一个非空segment，source_timerange与target_timerange均从0开始且各自时长相同，speed=1，视频volume=0，音频volume=1，clip的缩放1、旋转0、平移0、alpha1。
普通样本：canvas ratio=original，视频21146666、音频及全局duration21159184；materials.beats两个记录均enable_ai_beats=true、gear=4、gear_count=5、mode=1；两个独立beats_points_5_gear.json含beat_infos和points数组（例如首点460、250，数值尺度符合毫秒但未验证全部格式）。存在1条非空filter轨和2条非空effect轨，另有空轨。不是对CapCut特效算法的逆向。
AI样本：canvas ratio=9:16，视频15080000、音频及全局15092000（按微秒解释）；driver_video_duration=14967（毫秒口径，与此前duration_ms证据一致），视频素材配置432×768，非实测模型产物。materials.beats一个记录，enable_ai_beats=false、gear=404、gear_count=0、mode=404、user_beats=[]、beat_speed_infos为空；无独立节拍文件。无独立滤镜/特效轨，但视频segment的extra_material_refs关联一个filter（value约0.503，visible=true），音频segment关联一个audio_effect（time_range duration=0），响度调整enable=false。不能证明音效实际生效，也不能用无独立轨道断言无滤镜。
模板配置显示生成和成品编排分离；参考动作、视频轨和音频轨时长存在差异。没有参考视频本体或对应实际成片，不证明CapCut如何补齐最后12ms或如何处理动作音频相位，更不能证明目标三人模板机制。AI样本未启用自动节拍检测，不代表全部AI模板无需节拍检测。
## 2. 官方模型限制
https://docs.byteplus.com/en/docs/byteplus-vision/dreamactor-m2-0-api-document 本轮重新核对：cut_result_first_second_switch 默认true，移除生成开头1秒过渡。不能推断输出时长必然等于参考时长减1秒，亦不能因此再次裁掉1秒或固定将音乐移动1秒。必须保存实际模型参数、参考和产物时长以及预览校准结果。
https://ffmpeg.org/ffmpeg-filters.html ：scale、pad、crop、fps、atrim、adelay、apad可构成CPU渲染路径；本轮本地FFmpeg/FFprobe 7.1.5，不盲用最新版文档的新增选项。
## 3. 最小渲染契约
输入：已下载并校验的原始模型视频、可选授权音乐、冻结的渲染配置。输出：本地MP4及媒体探测/校验报告。渲染器不访问模型、不修改模板、不负责重试计费或任务状态；Workflow调用并持久化。
一期单视频+可选单音轨。目标默认720×1280、30fps、H.264/yuv420p、AAC 48kHz（音乐存在时）、MP4 faststart。适配保持宽高比，contain为建议安全默认（完整保留画面），cover为作者明确选择并检查预览的铺满模式。这是对专题一示例cover的建议修订，待整体评审。方形像素、旋转及非标准SAR在预处理或渲染显式归一化；本轮只测方形像素输入，非方形SAR待测。25->30fps属于帧率重采样，非AI补帧。
时长以实际视频流PTS及输出帧数为依据，不用容器总时长或固定参考长度强制截断。内部业务配置毫秒，媒体计算保留有理数/时间基，最终量化到输出帧和音频采样。初期不自动变速、不无条件补画面、不循环舞蹈，不因音乐更长而延长视频。生成时长偏差与动作漂移记入质量检查；超出模板容许偏差需人工核对，而非自动重生成。阈值在真实模型实验后确定。
音乐：模板音轨默认替换原声；无音乐时明确静音输出（不保留模型原声作为隐式回退）。建议增加可选 music_source_start_ms>=0、music_delay_ms>=0（默认0）；前者从音乐源跳过指定时长，后者延后音乐在成片开始位置；不允许延迟超出视频、非法时间。音频较长裁到实际输出视频时长，较短补静音，不自动循环。先将参考舞蹈与音乐对齐制作模板，模型生成后通过预览验证相位，必要时校准偏移并冻结模板版本。固定偏移不能修复非线性动作漂移；不能把自动卡点当已实现。
暂缓：滤镜库、节拍自动检测、速度曲线、复杂时间轴、关键帧、光流插帧、多人独立图层合成、硬件加速。保留供应商内容标记，不设计移除标记功能。
## 4. 实际CPU实验
本轮使用 Python 标准库及FFmpeg 7.1.5，在临时目录生成合成素材（不使用用户照片或原备份音乐）：3秒480×768/25fps测试图案视频，带220Hz原声；1.5秒48kHz WAV，1.000至1.200秒含880Hz脉冲，其余静音。对contain、cover两种模式分别转720×1280/30fps/方形像素，映射视频与独立音乐，音乐延后250ms，apad+atrim=duration=3。命令核心：
- contain: scale=720:1280:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=720:1280:(ow-iw)/2:(oh-ih)/2,setsar=1,setpts=PTS-STARTPTS,fps=30
- cover: scale=720:1280:force_original_aspect_ratio=increase:force_divisible_by=2,crop=720:1280,setsar=1,setpts=PTS-STARTPTS,fps=30
- audio: asetpts=PTS-STARTPTS,adelay=250:all=1,apad,atrim=duration=3
- map 0:v:0及1:a:0，libx264/yuv420p/AAC，-movflags +faststart。实验用ultrafast及2线程，不作为生产画质配置。
第一次测试采用fps=30,setpts=PTS-STARTPTS且全局-t 3，ffprobe返回90帧但视频duration=2.966667、avg_frame_rate=2700/89，断言失败。将时间戳归零放到fps之前并移除全局-t（音频已显式裁切）后复测通过；两处同时改动，未隔离根因，不能断言某一个选项普遍有错。
最终两种适配均输出720×1280、30/1、90帧、SAR1:1，视频/音频duration各3.000000秒，H264/AAC。解码音频后首次绝对采样值>2000位于1.25004秒（预期1.25，阈值测试容差25ms），2秒之后绝对采样值均<100；证明测试素材中固定延迟及静音尾部成立，不代表实际舞蹈卡点误差。两种输出均通过ffmpeg -xerror全流解码；无音乐分支以-an输出仅视频流，检查通过。未测试真实模型视频、VFR、非方形像素、损坏媒体、长任务性能和真实崩溃恢复。实验未上传任何媒体，未产生API费用。只验证本地后处理。
## 5. 工程验收与恢复
FFmpeg参数列表执行，不拼接shell；明确输入输出路径，限制CPU/内存/时限，进程退出码非0则失败，临时输出不发布。记录FFmpeg版本及执行参数摘要；ffprobe核验尺寸、编解码、时长、帧率、流数与起止时间；必要时完整解码。先临时文件校验，再同文件系统原子替换，Workflow写SQLite；启动核验文件和DB一致性。渲染重试使用原始视频，不再调用AI。质量检查不能只用ffprobe代替人脸、舞步及音乐同步评价。
正式验收补充：VFR及旋转元数据、非方形SAR、奇数像素、音频短/长/缺失、正负相位（分别源裁切和延时）、不整帧时长、首秒开关、错误输出/磁盘不足、进程被取消、替换后DB未提交、音乐授权及标记保留。人工预览确认全身未裁切及舞步节拍。
## 6. 跨模块初步复核
模板引擎：需评审默认fit从cover改为contain及增加可选音乐源起点/延时；不做通用剪辑时间轴。
工作流：rendering可独立重跑；成功以成品校验完成为准，AI成功不等于成片成功。
模型：记录首秒裁切参数，输出真实流信息，不硬编码音频偏移。
资源：原始模型产物和最终成品分离；实际媒体类型优先于扩展名。
现有五个专题的设计边界初步一致，但这不是完整独立架构评审。用户要的三人舞蹈是核心目标，首版单人仅是技术验证门槛，不得在整体方案中把三人无限延期；多人参考图+单人动作一次生成需进入正式实验计划。
## 7. 裁决
采用FFmpeg CPU本地渲染、单视频单音乐、保持比例适配、明确音频偏移、输出校验。暂缓自动卡点和复杂特效。五大专题首轮研究完成，下一步统一架构评审、关闭跨模块冲突、明确多人模板验证与预算，再提交完整实施方案审批。没有真实生成、没有独立专家评审、没有产品代码修改，未合并main。