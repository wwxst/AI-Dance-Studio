# CapCut AI 舞蹈模板机制：第一轮证据研究
日期：2026-12-03。状态：研究完成第一轮，架构候选待实验；不代表生产选型已批准。

## 1. 范围及证据
实际重新打开三份 iMazing 备份；第一份 507 条目/331 文件，第二与第三份均 984 条目/709 文件且 SHA-256 完全一致。按文件路径及 CRC 对比第一与第二份，新增478、删除100、修改141个文件。研究仅使用脱敏后的字段和结构，不提交原始备份、个人照片、URL、令牌、账户标识或任务 UUID。
目标 Haters Gonna Hate（公开模板 ID 7713148173623086357）未在本次扫描的外层文件与内嵌 ZIP 中找到，不能将其他样本的结论直接归因于该模板。

## 2. 动作迁移样本
证据位置：
- Container/Library/com.lemon.template/my.template/template_<id>_<hash>.zip
- Container/Library/com.lemon.template/template.json.zip/template_json_zip_<id>_<hash>.zip
- Container/Documents/com.lemon.drafts/<draft>/template.json
- 同草稿 common_attachment/attachment_async_tasks.json、attachment_clipflow_cache.json

模板 ZIP 中 attachment_async_tasks.json 的 tasks[0].request_payload 是嵌套 JSON 字符串；字段 duration_ms=14967，ref 包含 person（role_type=human）和 movement，各一个 URI，model_id=dream_actor_2，seed 存在，另有 babi_param。历史任务 req_key=aigc_video_generate_movement，result_payload.algo_req_key=dreamactor_m20_gen_video，err_code=0，status=23，duration=90363，output_video.width=480、height=768。状态数字不自行定义为通用协议；有结果且错误码为0支持该历史任务已完成的判断。历史耗时字段按毫秒解释，不能作为稳定性能基准。
当前草稿 tasks[0].request_payload.exp_move_drive_payload 同样包含模型、时长和两个参考输入，另有 algorithm_info_list，SDK 22.7.0。当前任务 status=2，没有最终结果。
template.json 路径 materials.videos[0].video_algorithm.ai_motion_driven 包含 driver_model_id、driver_material_type=video、driver_video_duration=14967、origin_material_type=image、driver_video_path、output_path。algorithms[0].type=MotionDriven，prompt为空；ClipFlow task_info.prompt 也为空。不排除服务端内部存在隐式文本条件。
画布 720×1280，fps=30，duration=15092000（微秒口径）；视频片段 15080000、音轨15092000。有滤镜、音效、音轨。历史任务输出尺寸与画布不相同，不能把画布配置当成实测导出文件规格。

## 3. ClipFlow
attachment_clipflow_cache.json 的 node_infos 顺序：ClipflowVideoClipNode、UploadNode、ClipflowRefMaterialUploadNode、AIEffectTaskParamNode、RemoteTaskNode。
前四节点状态6，末节点状态2且无响应；上传响应有 tosId/expire，参数节点返回 file_uri、babi_param、id、exp_move_drive_payload、algorithm_info_list。参考素材节点响应为空；不可断言本次实际重新上传了参考视频。节点职责根据名称和字段推断，不能据此声称已还原调度器源码。
历史任务还有队列、进度、预计时间、远程任务ID、下次查询时间和持久化相关字段。架构借鉴这些需求即可，不复制私有协议与状态编号。
另一 AI 图片样本保存了嵌套 prompt，说明至少存在文本驱动与动作驱动两种配置。原始提示词不发布。
当前未取得参考舞蹈视频本体、服务端代码、权重及目标三人模板的具体机制；创作者发布流程未验证。

## 4. 模型研究
DreamActor-M2 论文、官方演示与 BytePlus DreamActor M2.0 API 的公开服务标识 dreamactor_m20_gen_video_cvtob 和备份标识高度吻合，支持同系列判断，不能证明内部模型快照完全相同。M2 直接利用参考视频运动信息，不需要调用方提供骨骼序列；官方支持多人物输入，并建议人数匹配或用单人动作驱动多人图片。公开 API 文档给出最长30秒参考视频、720p/25fps输出、标称RTF约18、报价0.05美元/秒（官方介绍标注单并发）。15秒约0.75美元，1000条约750美元，未计重试和其他环节；实际账单需验证。未找到官方可下载M2权重。
- API基线：DreamActor M2.0，官方 BytePlus/Replicate 接入，不使用 CapCut 私有接口。
- 自部署首选候选：Wan-Animate-2（14B），原始参考视频输入，公开推理代码及 Base/Distillation 权重，模型卡 Apache-2.0；官方默认720p配置8×A800，480p测试2×A800，不能承诺消费卡性能。其官方流程另需图像描述文本，不等于文本控制具体舞步。
- 对照：Wan2.2-Animate-14B（Apache-2.0，动作及表情迁移、人体替换）；SteadyDancer（首帧保持，权重及推理代码已发布）；MimicMotion/StableAnimator（姿态条件方案，检查基础模型与权重的商业许可后使用）。不依据论文自报指标宣称真实质量优劣。
来源：
https://arxiv.org/abs/2601.21716
https://grisoon.github.io/DreamActor-M2/
https://docs.byteplus.com/en/docs/byteplus-vision/dreamactor-m2-0-api-document
https://docs.byteplus.com/id/docs/byteplus-vision/dreamactor-m2-0-introduction
https://replicate.com/bytedance/dreamactor-m2.0
https://github.com/Wan-Video/Wan-Animate-2
https://huggingface.co/Wan-AI/Wan2.2-Animate-2-14B
https://huggingface.co/Wan-AI/Wan2.2-Animate-14B
https://github.com/MCG-NJU/SteadyDancer
https://github.com/Tencent/MimicMotion
https://github.com/Francis-Rings/StableAnimator

## 5. 当前工程与建议
已读取 main 的 README.md 与 app/main.py、app/sub2api.py、app/db.py 入口和函数结构。现有 v0.2.0 FastAPI/SQLite/原生前端，Grok经Sub2API走提示词和参考图片生成，参考视频人物替换未启用。保留已有上传、会话隔离、任务查询、下载与前端；不将Grok文字驱动冒充固定动作迁移。
候选最小架构：
- Template：自有版本化JSON，记录输入槽、固定参考动作资产、可选构图步骤、模型能力要求、输出画布、音轨和裁切规则；以自有或合法授权素材为基础。
- Motion backend：统一 image+driving_video 请求和返回；先一个官方API适配器、再一个开源后端，Grok文字生成作为独立模式保留。
- Job runner：SQLite持久化，queued/submitting/submitted/running/rendering/succeeded/failed/cancelled 等状态按本地语义定义；保存远程任务ID，重启后恢复查询，提交响应不确定时不盲目重试，避免重复扣费。单worker起步，不引入Redis/Kafka/通用DAG。
- Renderer：FFmpeg 处理画布适配、裁切、音频、编码，校验实际输出；原始AI产物单独保留。不自研人体骨骼算法。
- 多人候选：先将一张人物图构图为三人参考图，使用单人驱动视频一次生成；再测试人数匹配的三人参考视频；独立生成三条再合成只作回退/对照。目标模板是否如此仍未知。

## 6. 验证计划
冻结输入素材和目标舞步，使用有授权的测试人物和舞蹈，先测3组人物×3种动作×2种人数（单/三人）×2次重复=36条/模型；先用其中小样筛查预算与接口能力。输出统一时长与分辨率做盲评，原始输出同时保留。记录身份稳定、动作同步（可用姿态误差辅助测量）、人物数量正确率、手脚/遮挡瑕疵、成片成功率、P50/P95耗时、峰值显存、每条合格成品成本。多人无法可靠配对时单独记录，不丢弃失败样本。API不支持seed则记录限制；本地固定可用seed和版本。
选择标准：先达到动作可复现和身份稳定，再比较合格成品成本；没有真实实验前不锁定生产模型，不承诺单卡能力，不进入产品开发。当前运行环境未发现可用nvidia-smi，未执行模型推理、未调用付费API，未做独立专家评审。研究报告只是第一轮证据结论。
