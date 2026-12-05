# P3B 实施记录：SQLite 迁移与 Workflow Provider 接入
日期：2026-12-04
状态：已实现；六平台 CI 全绿；Draft PR #1 待评审，未合并。

## 实施范围
完成 P3B：SQLite schema v2、旧库安全迁移、Workflow 改用统一 Provider 契约。继续只使用 mock Provider；真实模型、TOS 和付费模式均未启用。

## 数据库
- 新增 src/ai_dance_studio/database.py，以 PRAGMA user_version 管理 schema version 2。
- 对 P1 旧库先使用 SQLite backup API 生成 engine.db.pre-p3b.bak，再在单个事务中重建 jobs 表。
- 将 mock 约束从 CHECK(mock=1) 改为 CHECK(mock IN (0,1))，保留既有 mock=1 数据。
- 保留 jobs、attempts、artifacts、resolutions 的原有数据与外键关系；迁移结束执行 foreign_key_check。
- attempts 新增 provider_status、provider_request_id、error_code、error_category、result_uri、result_expires_at、estimated_cost_microusd、cost_currency、actual_cost_microusd、cost_status。
- 费用以整数微美元字段存储；actual_cost 默认 NULL，未伪造真实账单。
- POSIX 系统上将数据库和迁移备份权限限制为 0600；Windows 继续使用父目录 ACL。

## Workflow
- Workflow 使用运行时可检查的 Provider Protocol，不再要求 FakeProvider 具体类；测试了非 FakeProvider 子类的结构化 mock adapter。
- Workflow 用 GenerationRequest 提交，用 RemoteTaskRef 查询/取消，并明确映射 Accepted、Rejected、Unknown、Pending、Ready、Failed、Cancelled、Unavailable、Unknown 等结果。
- 请求素材从冻结模板舞蹈视频和本地合成 PNG 生成 AssetReference，包含本地 file URI、SHA-256、MIME、大小、尺寸和时长。
- P3B 强制 is_mock=True；任何真实 Provider 在构造 Workflow 时就被拒绝。真实提交开关留到 P3E。
- 提交未知或进程中断时保留预算并进入 submission_unknown，不会自动重发；Unavailable 也保留预算。
- 仅在 Provider 明确确认取消或远端进入终态时释放预留；FakeProvider 声明不支持远端取消。
- Ready 返回的临时 result_uri 仅存本地数据库；get/CLI 状态输出统一脱敏。原始 artifact 写入并提交校验和后清空 result_uri 与 expires_at。
- 保留 FakeProvider 的旧字符串调用重载作为兼容层；Workflow 已切换为 typed contract。

## 兼容性与恢复
- 保留原有进程锁、提交前持久化 submitting、提交后持久化 remote_id、进程恢复将遗留 submitting 转成 submission_unknown 的边界。
- FakeProvider 仍使用独立 SQLite 模拟远端服务；reconcile 只允许在 mock Provider 上调用本地 lookup 证据。
- 修正 storage.py：grace_seconds=0 表示立即清理，避免 Windows/粗粒度文件系统时间戳使刚创建的孤儿目录漏清理。

## 测试与 CI
- 新增 P3B 数据库迁移测试：旧数据/外键保留、旧库备份、迁移幂等、mock 布尔约束、新库 schema version、POSIX 文件权限。
- 新增 P3B Workflow 测试：typed request 内容、结构化 Provider 注入、真实 Provider 被阻止、提交 Unknown/Rejected、各类 Poll 状态、轮询异常、结果 URL 脱敏与清理、远端取消。
- 更新 P1 Workflow 测试使用 typed submit/poll 参数，同时继续验证丢失响应、崩溃恢复、reconcile、取消、重试和本地渲染。
- GitHub Actions Run #47294882852：Ubuntu/macOS × Python 3.12/3.13 均 111 passed；Windows × Python 3.12/3.13 均 110 passed、1 skipped（POSIX 文件权限测试在 Windows 跳过）。六个矩阵任务全部成功。
- Pull request CI Run #47294892232 也成功。

## 未做
- 未调用 BytePlus / Replicate API。
- 未上传图片/视频到 TOS，也未配置云凭据。
- 未启动付费模式、未产生模型费用。
- 未合并 main。
- P3C 仍待实施：TOS Asset 上传/预签名 URL/临时对象生命周期，使用 fake TOS 或本地模拟服务测试。
