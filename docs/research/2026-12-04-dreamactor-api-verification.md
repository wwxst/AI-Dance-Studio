# DreamActor M2.0 官方接口复核
日期：2026-12-04
范围：只核对 BytePlus Vision AI DreamActor M2.0 与 Replicate 同模型渠道，不执行真实请求、不使用密钥、不上传素材。

## 1. 结论

首选渠道仍为 BytePlus Vision AI DreamActor M2.0。官方接口、官方 Python SDK、输入约束、任务状态、输出保留期、标价和多人能力均已有公开资料支持。它符合本项目的 motion_transfer：一张人物图片加一段舞蹈参考视频，输出人物跟随参考视频动作的 MP4。

Replicate 的 bytedance/dreamactor-m2.0 是同名同系列模型的另一托管渠道，不是另一种模型算法。它可作为人工切换的渠道备选，不应在 BytePlus 提交结果不明时自动切换，否则可能重复付费。

## 2. BytePlus Vision AI 接口

服务地址：https://cv.byteplusapi.com

提交：
- HTTP POST
- Action=CVSync2AsyncSubmitTask
- Version=2024-06-06
- Service=cv
- Region=ap-singapore-1
- req_key=dreamactor_m20_gen_video_cvtob
- 输入图片二选一：image_urls（数组，1张图）或 binary_data_base64（数组，1张图）
- video_url：公网可访问的参考视频 URL
- 可选 cut_result_first_second_switch，默认 true，用于裁掉输出开头的一秒过渡

查询：
- HTTP POST
- Action=CVSync2AsyncGetResult
- Version=2024-06-06
- body 包含 req_key 与提交接口返回的 task_id

认证：
- HMAC-SHA256 AK/SK 签名
- X-Date、Authorization、Region、Service 等请求头
- Region=ap-singapore-1，Service=cv
- 官方 Vision AI IAM 文档说明可为 IAM 用户分配 Vision AI 权限；建议使用独立 IAM 子账号，不使用主账号 AK/SK。官方系统策略为 CVFullAccess；是否可进一步按单个 Action 收窄权限，应以账户控制台实际策略能力为准。
- 官方 Vision AI SDK byteplus-sdk 提供 VisualService.cv_sync2async_submit_task、cv_sync2async_get_result、cv_cancel_task。当前仓库已核对 SDK 源码版本 v1.0.63，并在 Python 3.12/3.13 六平台 CI 安装与导入验证。项目适配器只读取 BYTEPLUS_VISION_ACCESS_KEY / BYTEPLUS_VISION_SECRET_KEY，再显式调用 set_ak/set_sk；不把密钥写入配置文件、模板或数据库。

## 3. 输入、输出及模型能力

官方 DreamActor M2.0 介绍及 API 文档给出的约束：
- 图片：JPEG/JPG/PNG，最大 4.7 MB；文档列出的分辨率范围为 480×480 至 1920×1080，超出会按比例缩小。
- 视频：MP4/MOV/WebM，最长 30 秒，分辨率范围 200×200 至 2048×1440。
- 支持全身、半身、肖像驱动；支持真人、动画、宠物等主体。
- 输入为 1 张图片，可在一张图中包含一个或多个角色；另输入 1 段参考视频。
- 官方介绍明确列出 Multi-character Driving。
- 官方建议参考视频人物数量与图片人物数量匹配；同时说明单人参考视频驱动多人图片也可能更稳定。两种方案都应做真实对照，不预设结论。
- 输出 MP4、720P、25fps；输出画幅会尽量接近输入图片，但不保证完全相同。
- 官方给出的 RTF 约 18：10 秒输出典型约需 180 秒，繁忙时段可能更久。
- 官方标价 0.05 USD/输出秒，并列出 1 并发。5 秒约 0.25 USD，10 秒约 0.50 USD，均为按标价估算，不是实际账单。

注意：
- 当前引擎 asset.reference_image 生成 720×1280 竖图。官方 API 对分辨率的表述写为 480×480 至 1920×1080，而介绍页说明支持不同画幅。不能仅凭文字推断 720×1280 一定通过；需要在付费实验前核实文档/账户要求，或先向官方确认。
- API 没有公开 prompt、seed、duration_ms、输出帧率或输出分辨率的自定义字段。CapCut 私有参数 dream_actor_2、seed、duration_ms 不可直接移植。
- cut_result_first_second_switch 默认 true。它会裁掉输出开头一秒过渡，但实际成片时长、节拍偏移和音乐相位必须测量，不能直接假定成片一定精确少一秒。

## 4. 任务状态、错误和保留期

查询响应必须先检查最外层 code 是否为 10000；不为 10000 时忽略 data，不要继续解析内部状态。HTTP 200 不等于业务成功。

data.status：
- in_queue：排队中
- generating：生成中
- done：处理结束，不代表一定成功；还要检查外层 code/message，并解析 data.resp_data（JSON 字符串），确认其中有合法 video_url
- canceled：已取消
- expired：任务过期
- not_found：任务不存在或可能已过期

成功视频地址位于 resp_data.video_url，有效约 1 小时；任务记录可能在 12 小时后过期。生成结束后应尽快下载并校验成品，不要把供应商 URL 当作长期文件地址。

文档列出的业务错误：
- 50429：QPS 限流，供应商标为可重试
- 50430：并发限流，供应商标为可重试
- 50500：内部错误，供应商标为可重试
- 50501：内部 RPC/算法错误，供应商标为可重试
- 50510：内容预过滤失败，不建议重试

安全策略：查询属于只读请求，可退避重试；提交属于可能计费的写请求。接口文档没有公开幂等键或按本地业务 ID 查询提交结果的能力。提交超时、连接中断或进程在响应持久化前退出时，必须标记 submission_unknown，不能自动再次提交，也不能自动切换到 Replicate。供应商把某些错误码标为 retryable，并不等于客户端可以在提交结果不明时盲目重复创建任务。

取消：官方 SDK 有通用 CVCancelTask 方法，IAM 权限说明也提及取消任务；但 DreamActor M2.0 专属接口页面没有明确列出取消状态限制和计费停止语义。首版先将取消能力标为未验证。用户取消先记录 cancel_requested，继续查询已提交任务；只有供应商确认终态后才能释放远端在途预算。不能承诺取消就退款或停止计费。

## 5. 官方 SDK 复核

官方 SDK 仓库：https://github.com/byteplus-sdk/byteplus-sdk-python
官方 SDK 指南：https://docs.byteplus.com/en/docs/byteplus-vision/SDK-Usage-instructions

已核对源码：
- VisualService 提供同步转异步提交、查询和通用取消方法。
- SDK 使用 HMAC-SHA256 签名。
- 当前实现通过 requests.Session 发起请求；这几条 VisualService 路径没有自动重试循环。正式集成仍需封装异常、超时与业务 code，禁止在外层对未知提交结果自动重发。
- SDK 的 VisualService 使用单例式实例；应用内应只初始化一个配置好的客户端，不在多个任务中反复重建和改写 AK/SK。
- 已选官方 Vision AI 文档仍直接指向的旧版 VisualService SDK（byteplus-sdk 1.0.63），没有把 ModelArk 的 arkruntime 或通用 byteplus-python-sdk-v2 误当成 Vision AI SDK。CI 已在六平台安装和导入验证。SDK VisualService 为单例式实例，适配器限制一个进程只使用一组 Vision AK/SK，并设置连接/读取超时。

## 6. 素材 URL 与对象存储

BytePlus DreamActor 需要参考视频公网可读 URL。图片也可用 image_urls，或通过 binary_data_base64 直接提交。当前引擎只有本地文件，没有给 BytePlus 使用的远程上传层。

BytePlus TOS 官方预签名文档：
https://docs.byteplus.com/en/docs/tos/Presignature-overview-python-sdk
https://docs.byteplus.com/en/docs/tos/PreSignedURL

TOS 预签名 URL 可用于临时授权上传/下载；文档给出的有效期范围为 1 分钟至 7 天。持有 URL 的人可以在有效期内访问对应对象，因此 URL 本身就是临时凭证。

建议：
- 使用私有 TOS Bucket，不启用公开读。
- Asset 模块上传人物参考图与模板舞蹈视频，再生成只读 GET 预签名 URL。
- URL 不写日志、不放前端、不进入模板 JSON；数据库只在任务必要期间保存受保护的 URL 和到期时间，下载后清除。
- URL 有效期至少覆盖供应商任务可能读取输入的时间；具体 TTL、TOS 区域与 BytePlus Vision 服务之间的可读性必须通过账户/区域验证后确定。
- 固定模板舞蹈视频可按内容 SHA-256 缓存远端对象；人物图按任务上传；任务终结后按保留策略清理临时人物对象。
- 供应商返回的视频 URL 通过现有 download_to_file 下载。该下载器要求 HTTPS、精确主机 allowlist、拒绝重定向并限制大小/时间；真实结果域名和协议尚未通过真实任务验证，不能提前扩大 allowlist。

## 7. Replicate 同模型渠道

模型页：https://replicate.com/bytedance/dreamactor-m2.0
API 文档：https://replicate.com/docs/topics/predictions/create-a-prediction
文件保留说明：https://replicate.com/docs/topics/predictions/data-retention/

- 同样是 ByteDance DreamActor M2.0，输入 image 与 video，支持异步 prediction ID、查询及取消接口。
- 官方模型页标价 0.05 USD/输出秒。
- Replicate API 创建的 prediction 输入、输出、文件和日志默认约 1 小时后自动清理；需要及时保存成品。
- Replicate 是可人工切换的托管渠道，不是算法不同的第二个模型。两个渠道的服务实现、版本、计费细节和输出质量不能假设完全相同。
- BytePlus 提交结果未知时不能自动改走 Replicate，避免两边各生成一次。

## 8. 对当前仓库的影响

本轮复核的基线是 P2 验收分支 feat/clean-slate-engine，提交 a65d0b3：
- P2 最新代码测试已在 GitHub Actions Run #10 的六个平台通过，每个平台 81 passed。
- model.py 目前只有 FakeProvider。
- Workflow.__init__ 明确拒绝非 FakeProvider。
- jobs 表 mock 字段有 CHECK(mock=1)，现有 SQLite schema 不允许真实任务。
- enqueue 只接受一张人物图片；trio_clone 是把同一张人物照片重复排成三栏，不是三张不同人物照片。
- template.py 的 approved_model 当前可选；若提供，只接受 BytePlus DreamActor M2.0 的固定模型/版本/区域字段。
- download.py 已有受限 HTTPS 下载器，但真实供应商 CDN 域名尚未核实。
- 尚无 TOS 上传/预签名 URL 管理。
- workflow._local 使用本地 fixture 生成模拟视频，不能将模拟结果标记为真实模型预览。

## 9. 未验证项

尚未验证：用户账户是否开通 Vision AI、AK/SK 权限、真实账户计费与账单舍入、竖版 720×1280 输入是否直接接受、实际 CDN URL 主机与协议、CVCancelTask 对 DreamActor 任务的具体可取消状态、输出时长与 cut_first_second 开关的实际关系、真实单人/多人质量。

## 9. P3D 离线实现核验

已新增 `src/ai_dance_studio/byteplus_dreamactor.py`：
- 固定模型 req_key、API version、Service 和 Region；只发送官方文档字段 req_key、image_urls、video_url、cut_result_first_second_switch。
- 校验模型/版本/区域、图片 MIME/大小/尺寸边界、视频 MIME/时长/尺寸和公网 HTTPS 输入 URL；不允许 fake-tos.local、localhost、私网 IP 或 HTTP 输入 URL。
- Submit 只在 code=10000 且存在 task_id 时返回 Accepted；结构化明确错误映射 Rejected；传输异常或成功响应缺 task_id 映射 Unknown，绝不自动重发。
- Poll 先验证外层 code；非 10000 时忽略 data。状态映射覆盖 in_queue/generating/done/canceled/expired/not_found/未知值；done 时解析 resp_data JSON，缺失/损坏 video_url 映射 Failed。
- 结果 URL 按文档 1 小时计算 expires_at；取消能力保留 Unsupported，因为 DreamActor 专属取消与计费停止语义仍未验证。
- 官方 SDK 依赖锁定 byteplus-sdk==1.0.63；测试注入 stub VisualService，CI 只发合成响应，不触网。

六平台 CI（Run #47317787202，commit 5ce64c9）：Ubuntu Python 3.12/3.13 各 175 passed；macOS Python 3.12/3.13 各 175 passed；Windows Python 3.12/3.13 各 173 passed、2 skipped（POSIX 权限与 symlink 专测在 Windows 跳过）。

仍待真实账户核验：当前工作流的下载器只接受 HTTPS，而官方 DreamActor 查询示例中的 `resp_data.video_url` 示例写为 `http://xxxxx`。适配器会忠实解析 HTTP/HTTPS URL，但 Workflow 对 HTTP 结果 fail-closed，不会明文下载。申请 API 后必须先核实真实返回 URL 的协议；若真实服务只返回 HTTP，需要向 BytePlus 确认 HTTPS 方式或设计安全的可信转存方案，不直接放宽下载器。

本次没有真实 API 请求、没有付费生成、没有上传用户素材。
