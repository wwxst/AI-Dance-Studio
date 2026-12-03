# 专题四：Asset Engine（资源引擎）
日期：2026-12-03。首轮研究与设计提案，未实现产品代码。遵循全新引擎、SQLite+JSON+本地文件系统、云端AI推理基线。
## 1. 实际证据
重新读取 CapCut(2).imazingapp：709个非目录条目，非目录解压大小合计65057129字节。检查 Container/Library/com.lemon.template/my.template/ 下两个资源包与 template.json.zip/ 下两个配置包。
普通模板资源包5文件：JPEG、template.json、2个节拍JSON、MP3。FFprobe实测JPEG 576×1024；MP3仅音频流，时长21.159125秒。音频素材path的basename匹配包内文件；视频素材path不匹配。
AI动作模板资源包13文件：JPEG、MOV、template.json和10个附件JSON。FFprobe实测JPEG 432×768，MOV仅AAC音频流、没有视频流，时长15.091995秒。音频type=extract_music，path的basename匹配包内MOV；视频path不匹配。ai_motion_driven.driver_video_path及output_path均非空，参考视频basename不在包内。不能由文件扩展名推断真实素材类型。两个配置包分别1和12条目（后者含1目录），未包含实际媒体。备份另有com.lemon.aiassets、com.lemon.material、com.lemon.drafts、template_album_recently_used_assets/history.db等目录，但不据目录名称推断缓存、引用计数、去重或清理算法。
此前专题二/三已记录参考素材URL及上传节点；本轮读取专题三仓库原文，未重新推断CapCut私有协议。没有找到目标三人模板的参考舞蹈文件；不能将原备份资源用于公开模板库，未经授权的素材不发布。
## 2. 外部接口约束
DreamActor M2.0 官方文档（本轮重新核对）：https://docs.byteplus.com/ja/docs/byteplus-vision/dreamactor-m2-0-api-document 。JPEG/JPG/PNG最大4.7MB；参考视频MP4/MOV/WebM、最长30秒；图片可base64或URL，视频需远程可读URL。官方尺寸范围对竖屏的解释待实际接入校验，不照搬为通用素材限制。
BytePlus TOS私有对象+限时GET签名地址：https://docs.byteplus.com/en/docs/tos/Presignature-overview-python-sdk 、https://docs.byteplus.com/en/docs/tos/Generate-pre-signed-url-presign 。持有签名链接者在有效期内可读；链接不是公共权限但属于敏感凭据。采用同区域候选存储、最小权限，不开放本地端口、不把整个桶设公开。需实际验证模型可读取签名URL、过期和素材读取时机。Replicate官方SDK支持文件输入上传，公开说明JS SDK对Blob/File/Buffer最高100MB：https://replicate.com/docs/topics/predictions/input-files 。因此自建对象存储不是所有模型渠道的硬依赖，BytePlus直连优先用TOS；没有真实账户、未开桶、未上传资料、未产生费用。
## 3. 最小资源方案
本地文件为主：templates/<template_id>/<version>/template.json、manifest.json、assets/（固定参考舞蹈、音乐、封面）；jobs/<job_id>/input/、prepared/、raw/、output/、tmp/（人物原图、转换后输入、原始AI视频、最终成片及临时文件）。SQLite任务表记录版本和文件引用/哈希、媒体元数据、远程资源标识及生命周期，模板JSON仍为配置权威。第一版不建设独立素材数据库、全局内容寻址对象仓库、复杂引用计数或媒体服务。只对已发布固定素材的上传缓存做可选内容去重（键包含provider、账户/桶、区域、SHA-256）；相同内容不同文件名可复用同一个对象；不同内容不得覆盖原对象。原始用户照片与不同任务保持隔离，不做跨用户私有素材去重。
任务只引用不可变模板版本；用户输入复制或原子导入至任务目录，冻结字节哈希。任务仍有效时禁止删除所需版本及输入。先简单保留模板版本，用户明确删除任务或执行有引用校验的清理，再考虑自动GC。无外部用户系统的本地单机不虚构多租户保障。
## 4. 素材预检与转换
导入先限制字节、像素和解码资源，验证实际格式及可读性，不信任扩展名或Content-Type。图片 Pillow 解码、EXIF方向纠正、转换sRGB/RGB、去除EXIF/GPS等元数据；透明图背景策略明确；保留原图（可由用户删除），生成模型专用JPEG/PNG，保证大小符合能力约束；不过度裁切或美化人物。全身构图属于建议，自动检测/修补后置。
视频和音频用ffprobe读真实流、时长、宽高、旋转、帧率及编码；必要时有限超时的实际解码检查，单有ffprobe成功不等于文件完整。参考视频超30秒拒绝或由作者明确裁切，不偷偷截断舞步；首版优先原始合规参考视频，需兼容时FFmpeg转MP4/H.264/yuv420p并保留时长和动作节奏，音频分离为可选步骤；不默认变速或强行裁成人物丢失。音频只须有效音频流，MOV容器可以合法音频输入。所有转换记录输入/产物哈希和参数。模型尺寸约束由适配器解释，不能误用成片尺寸约束。
模板包导入使用相对路径、限制条目和解压大小、拒绝绝对路径/..、Windows驱动器路径/反斜杠绕过、重复及大小写冲突、符号链接、特殊文件与未声明资源；不自动执行脚本。内容哈希校验及媒体验证后才发布。下载限制HTTPS、允许的供应商域和重定向目标、大小、时限，避免访问本地/内网；临时写入，验证后同文件系统原子替换，再记录DB，崩溃恢复时核验孤儿产物。实际实现需区分原子可见性与断电耐久性（必要时fsync），不能保证文件和DB共同事务。
## 5. 远端素材生命周期
固定舞蹈首次使用时上传私有对象，后续同哈希同账户可复用；每次提交按需生成新的GET签名URL，期限覆盖预计排队和读取窗口，实际期限待实测。缓存对象身份而非仅缓存会过期的URL；链接过期并不等于对象已删除。用户照片优先base64，其他渠道按能力上传；日志不得记录照片字节、签名URL、凭据。远程资源在任务状态未知或仍需读取时不能提前清理。可为临时对象设保留期作为兜底（期限须覆盖在途任务和人工核对窗口），固定动作由模板库持有。远程删除和本地删除分别记录结果，不承诺供应商立即删除所有副本。对象存储费用包括容量、请求及可能的流量；暂无实际账户价格，不能承诺免费。首版不做CDN、上传集群、分布式缓存或全局自动GC。
## 6. 本轮实际小实验
临时目录执行 Pillow、FFmpeg、FFprobe及Python标准库：1) 1280×720 JPEG附EXIF orientation=6，转正后720×1280；2) 生成2秒360×640 H.264 MP4与2秒AAC-only MOV，探测分别仅video、仅audio流；3) 同一MP4复制不同文件名，SHA-256一致；4) 写入不完整.part时正式输出不存在，复制完整视频并probe验证后os.replace，目标哈希一致且.part消失。4项断言通过。源备份中的真实媒体探测也完成。未验证崩溃耐久性、恶意ZIP、云端签名URL、真实任务并发或正式产品接口。
验收要求：格式错报、超限、损坏、路径穿越、哈希变更、素材删除与任务恢复竞争、上传响应丢失、签名到期、云端清理失败、下载中断、磁盘不足、文件改名后DB未提交、音频MOV、竖屏旋转。需实际测试后才宣称实现。
## 7. 裁决
采用本地优先+固定模板资源包+任务独立目录+媒体探测+按需云端上传复用。BytePlus TOS为首选候选，不是已开通或确认可用服务；Replicate文件上传是替代路线。素材库仅管理授权舞蹈和音乐，不依赖CapCut私有资源链接。首轮研究完成，未修改产品代码、未调用模型、未独立专家评审。下一专题 Render Engine：音视频时基、画布适配、音乐卡点、首秒裁切对齐、FFmpeg成品校验。