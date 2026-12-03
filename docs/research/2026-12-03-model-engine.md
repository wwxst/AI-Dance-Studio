# 专题三：Model Engine
日期：2026-12-03。首轮研究及设计建议，未实施产品代码。

## 1. 依据和范围
已重新读取专题一和二的仓库文档；直接打开 CapCut(2).imazingapp，解析草稿 attachment_async_tasks.json 的 request_payload.exp_move_drive_payload：model_id=dream_actor_2，duration_ms=14967，ref 名称 person、movement，另有 seed。它是 CapCut 私有参数，不能直接移植到公开 API。目标三人模板仍未取得。首版只研究 motion_transfer；图生视频、视频换人、图像生成是独立能力，不作为静默回退。

## 2. BytePlus DreamActor M2.0
公开文档 https://docs.byteplus.com/en/docs/byteplus-vision/dreamactor-m2-0-api-document （网页标记更新 2026-10-15；正文通过搜索索引核对）
POST https://cv.byteplusapi.com/?Action=CVSync2AsyncSubmitTask&Version=2024-06-06；查询 Action=CVSync2AsyncGetResult。服务 cv，签名区域 ap-singapore-1；优先正式 SDK/AK-SK 鉴权，遵循 Vision AI IAM 权限；该模型文档另指向 API Key 说明，但本轮未验证具体账户的 API Key 鉴权方式，不套用 ModelArk 接口。
提交字段 req_key=dreamactor_m20_gen_video_cvtob，binary_data_base64 或 image_urls（二选一、仅一张图），video_url（公网可读参考视频），可选 cut_result_first_second_switch（默认 true，裁掉模型生成开头一秒过渡）。建议首轮显式设 true 并检验实际成片时长和节拍偏移；不能推断输出一定比参考视频短1秒。公开提交字段未列出 seed、prompt、duration_ms、输出fps或分辨率自定义，不能直接复制 CapCut 私有参数。图片 JPEG/PNG、最大4.7 MB；文档分辨率写480×480至1920×1080，纵向边界解释及实际缩放待验证；视频MP4/MOV/WebM、最长30秒、文档写200×200至2048×1440。多人物建议匹配人数或单人视频驱动多人图；单张图可包含多人，不等于可提交三张独立图。
查询必须先检查业务 code=10000，再解析 data.status；done 且 resp_data（JSON字符串）内有合法 video_url 才可判结果可取，下载及媒体校验另行处理。in_queue/generating 为未完成，canceled 为已取消，not_found/expired 为不可取回或需核对，不自动重新付费。外层非成功code不要解析data；HTTP200不代表业务成功。50429/50430表示限流，50500/50501内部错误，50510内容预过滤失败；查询可按策略退避，提交发生不确定错误不能因文档称可重试就盲重发。结果URL约1小时、任务可能12小时过期。未确认幂等、主动取消、seed、费用查询接口。不能宣称远端 exactly-once。
https://docs.byteplus.com/ja/docs/byteplus-vision/dreamactor-m2-0-api-document
https://docs.byteplus.com/en/docs/byteplus-vision/vision-ai-iam-policy

## 3. 替代渠道与模型
Replicate 官方模型 https://replicate.com/bytedance/dreamactor-m2.0 ：image、video文件输入，公开标价0.05美元/输出秒。异步 POST /v1/models/bytedance/dreamactor-m2.0/predictions，Bearer token，保存 prediction.id；GET /v1/predictions/{id}；公开平台支持取消端点，实际模型取消及费用仍需验证。输出文件/API输入输出通常一小时后删除；实际落盘不能等用户查看页面。支持平台文件上传能力，具体大小和模型接口的可用性需实测；因此对象存储不是所有接入渠道都必须自建，BytePlus 直连仍需可读参考URL。两渠道属于同系列模型，不是两种不同算法；不能假设权重、参数、质量完全相同。
https://replicate.com/docs/reference/http
https://replicate.com/docs/topics/predictions/create-a-prediction
https://replicate.com/docs/topics/predictions/output-files
阿里云 wan2.2-animate-move（不是 Wan-Animate-2）：https://docs.modelstudio.console.alibabacloud.com/en/model-studio/wan-animate-move-api 。Bearer + X-DashScope-Async: enable；北京/新加坡 workspace 域名，image_url 与 video_url 均公网可读，parameters.mode=wan-std/wan-pro。图像最大5MB；视频2–30秒、最大200MB；task_id及结果URL有效24小时，建议15秒轮询。状态PENDING/RUNNING/SUCCEEDED/FAILED/CANCELED/UNKNOWN，未知状态不当作失败。多人能力未确认。价目 https://www.alibabacloud.com/help/en/model-studio/model-pricing ：北京标准/专业0.06/0.09美元每输出秒，新加坡0.12/0.18；新加坡免费额度不同语言及版本资料冲突，近期英文版写无免费额度，预算不计免费额度。15秒分别0.90/1.35/1.80/2.70美元；Replicate 0.75美元。均为标价估算，未验证实际账户价格、税费、舍入、失败费用或直接 BytePlus 报价。历史报告人民币报价不可直接用于当前国际账户。
Wan-Animate-2 自部署暂缓，无本地GPU，无真实推理结果。

## 4. 最小模型适配器
首版只实现一个真实 provider（BytePlus 优先；若正式服务开通受阻才选 Replicate）及本地 FakeProvider 用于无费用测试，不同时开发所有候选。
契约：validate(request, assets) -> preflight; submit(request) -> accepted(remote_id) / rejected / submission_unknown; poll(remote_id) -> pending / result_ready / failed / cancelled / unavailable / unknown; cancel(remote_id) 可选且显式声明能力。记录 provider/model/接口版本、地区、实际传递参数、参考资产哈希、提交尝试、本地及远程ID、供应商状态、错误码、可安全保留的请求ID、结果与到期信息。能力声明最少包括输入方式、格式/时长/大小约束、可用参数、取消支持、输出保留期限及报价配置；未知值保持未知。传输错误与业务结果分开，未知响应不触发新生成。
模型选择在任务创建时明确冻结；模板描述 motion_transfer，可选限定经预览验证的模型。不得生成中静默切换供应商；换模型需要新任务/尝试、预算授权及预览验证。无真实进度则只报告阶段。
模型层不拥有任务数据库状态机、模板版本或渲染；工作流层持久化；资源层负责文件与远程可读素材。鉴权从本地环境/密钥存储加载；不记录Base64、签名URL、凭据或用户素材，下载URL单独保护，限制协议、目标与大小，验证媒体；保留供应商内容标记，不绕过审核。
价格用币种+计费单位+精确小数+版本时间，区分预估/预留/实际/未知。按预计输出时长估算，实际以账单为准，取消不等于退款。

## 5. 本轮小实验
在临时 Python 脚本中运行10个合成 BytePlus 响应映射断言，10/10通过：in_queue、generating、done合法结果、外层失败但含done、done缺链接、JSON损坏、expired、not_found、canceled、未知状态。仅验证状态解释，不是SDK或完整适配器测试，不发送网络请求，不验证URL安全、账单、真实生成质量。
正式测试建议先用同一授权全身人物图和5秒/10秒固定舞蹈各生成一次，Replicate 标价约0.75美元合计（实际输出时长计费）；若初测通过再进行单人/三人构图、动作复杂度、遮挡等对照。额外模型及重复实验须先核对预算。比较动作和音乐同步、身份保持、人数、全身完整、失败率、每条合格成片成本及耗时；留存原始视频、ffprobe信息、参数、费用。输出首秒裁切开关做独立对照，不能假定音频偏移量。多人结果、模型版本一致性均未验证。
## 6. 结论
采用云端动作迁移模型 + 最小异步适配器；BytePlus优先，Replicate替代接入，万相对照，Wan-Animate-2后续。尚未获得正式账号/API凭据，未执行付费调用或独立专家评审，未修改产品代码。下一专题 Asset Engine：素材存储、URL上传、内容校验、生命周期和隐私。