# P3D 实施记录：BytePlus DreamActor M2.0 Provider
日期：2026-12-04
状态：代码完成；六平台 CI 全绿；未调用真实 API。

## 官方接口与 SDK
- 服务：BytePlus Vision AI DreamActor M2.0。
- req_key：dreamactor_m20_gen_video_cvtob。
- API Version：2024-06-06。
- Service / Region：cv / ap-singapore-1。
- 官方 Vision AI SDK：byteplus-sdk==1.0.63，VisualService 提供 cv_sync2async_submit_task 与 cv_sync2async_get_result。
- 不使用 ModelArk Seedance/Ark runtime API。Vision AI 官方 SDK 文档仍指向 byteplus-sdk-python。

## 新增实现
文件：src/ai_dance_studio/byteplus_dreamactor.py

1. BytePlusDreamActorProvider 实现现有 Provider Protocol。
2. 专用凭据环境变量：BYTEPLUS_VISION_ACCESS_KEY、BYTEPLUS_VISION_SECRET_KEY。构造函数和 repr 不暴露密钥；不读写 Git 文件、模板或 SQLite。
3. 输入检查：固定模型/版本/区域；图片 JPEG/JPG/PNG，4.7 MB 上限；视频 MP4/MOV/WebM，30 秒上限；输入 URL 必须 HTTPS，拒绝本地/私网/测试域名。
4. 请求体只含官方字段：
   - req_key
   - image_urls（单张图）
   - video_url
   - cut_result_first_second_switch（默认 true）
5. 提交映射：
   - code=10000 且 data.task_id 合法 → SubmissionAccepted。
   - 明确结构化错误 → SubmissionRejected，并按官方错误码标记 retryable。
   - 网络异常、响应畸形、成功响应缺 task_id → SubmissionUnknown，不重发。
6. 查询映射：
   - 外层 code 必须为 10000，否则忽略 data。
   - in_queue/generating → Pending。
   - done → 解析 resp_data JSON，验证 video_url。
   - canceled → Cancelled。
   - expired/not_found → Unavailable。
   - 未知状态 → Unknown。
7. 结果 URL 按官方约 1 小时有效期设置 expires_at。
8. cancel() 返回 Unsupported；未验证 DreamActor 专属取消/停止计费语义。
9. SDK VisualService 是单例式实例；当前适配器每进程只允许一组 Vision AK/SK，并设置连接与读取超时。

## 测试
新增 tests/engine/test_p3d_byteplus_dreamactor.py，覆盖：
- 官方请求体字段与默认 cut switch。
- 提交成功、明确错误、可重试错误码、非重试错误码、超时/未知提交、畸形响应。
- 排队、生成、完成、取消、过期、not_found、未知状态。
- code != 10000 忽略 data。
- resp_data JSON 损坏、缺失 video_url、非法 URL。
- 账号范围、取消能力、密钥 repr、模型/版本/区域、图片视频格式/大小/时长和 URL 校验。
- SDK 版本及所需 VisualService 方法可导入。

## CI
Run #47317787202，commit 5ce64c9416756ee0950b5293b229b8cf097a60d9：
- Ubuntu Python 3.12 / 3.13：各 175 passed。
- macOS Python 3.12 / 3.13：各 175 passed。
- Windows Python 3.12 / 3.13：各 173 passed、2 skipped（POSIX 权限与 symlink 专测）。

## 未解决但已明确标记
- 官方查询响应示例的 video_url 是 http://xxxxx；现有 Workflow 下载器只允许 HTTPS。当前适配器会解析该 URL，但 Workflow 对 HTTP fail-closed。真实 API 申请后需确认实际 URL 协议，不擅自放宽 HTTPS 安全策略。
- 官方图片分辨率范围描述与 720×1280 竖图的方向语义不明确；离线校验采用方向中立包络，真实请求前需要账户/官方确认。
- 真实 TOS 尚未接入；P3E 先实现 TOS adapter 和默认关闭的 paid-mode。
- 没有真实请求、没有付费、没有上传用户素材。
