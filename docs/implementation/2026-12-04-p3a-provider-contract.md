# P3A 实施记录：Provider 契约与 FakeProvider
日期：2026-12-04
状态：已实现；六平台 CI 全绿；Draft PR #1 待评审，未合并。

## 范围
仅完成 P3A：新增 provider-neutral 类型、Provider Protocol、FakeProvider 的契约实现与契约测试。没有接入真实 Provider、TOS、SQLite 迁移或修改真实工作流状态机。

## 代码变化
- 新增 src/ai_dance_studio/provider.py：AssetReference、GenerationRequest、RemoteTaskRef、ProviderCapabilities、Provider Protocol，以及提交/查询/取消结果类型。
- FakeProvider 实现统一协议：validate 不发网络；typed submit 返回 SubmissionAccepted；typed poll 将已知模拟任务映射为 PollReady、未知任务映射为 PollUnavailable；cancel 明确返回 CancelUnsupported。
- 为维持 P1 工作流兼容，FakeProvider 暂时保留 submit(job_id)->str、poll(remote_id)->str 的字符串调用形式。P3B 才会迁移 Workflow 到 typed contract，不在本批次扩大范围。
- AssetReference 和 PollReady 的 URI 字段不出现在 dataclass repr 中，避免签名 URL 在普通日志中泄露。
- GenerationRequest 复制并冻结 options；校验 JSON 兼容性与大小。
- ProviderCapabilities 的 None 表示尚未核实，避免把未知能力填成猜测值。

## 测试
新增 tests/engine/test_provider_contract.py，覆盖协议结构、typed 提交与查询、状态区分、取消未支持、外部账户拒绝、旧接口兼容、参数校验、options 不可变和签名 URL 脱敏。
验证结果：GitHub Actions Run #47286643187，Ubuntu/Windows/macOS × Python 3.12/3.13 六个矩阵任务全部成功；每个平台均为 91 passed。新增 P3A 测试在隔离本地环境另行运行，10 passed。Draft PR #1（https://github.com/wwxst/AI-Dance-Studio/pull/1）用于后续审阅，尚未合并。

## 未做
- 未修改 Workflow / SQLite schema。
- 未调用 BytePlus / Replicate API。
- 未上传图片、视频或创建 TOS 对象。
- 未引入凭据、真实费用或付费开关。
