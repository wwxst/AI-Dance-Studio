# P3C 实施记录：TOS Asset 适配与安全下载
日期：2026-12-04
状态：代码已实现；Ubuntu / Windows 四个 CI 矩阵任务通过；macOS 两个任务仍在 GitHub Actions 排队；Draft PR #1 未合并。

## 实施范围
完成 P3C 的离线实现：统一对象存储接口、FakeTOS、本地 SHA-256 缓存、任务级素材隔离、签名 URL、对象生命周期、结果下载接入和过期 URL 刷新。没有接入真实 TOS、真实模型或云凭据。

## 新增对象存储层
- 新增 src/ai_dance_studio/asset_store.py。
- 定义 AssetStore Protocol、StoredObject、PresignedGet。
- FakeTOS 使用本地文件系统保存对象，使用 SQLite 保存对象 SHA-256、大小和 MIME 元数据。
- FakeTOS 生成带过期时间和 HMAC-SHA256 签名的 HTTPS 形式 URL；read_presigned 在本地验证签名、过期时间和对象完整性，不发 HTTP 请求。
- 对象 key 拒绝绝对路径、空路径段、点路径、反斜杠、控制字符和 symlink 路径；上传使用同目录临时文件与原子 hard-link 发布，拒绝同 key 不同内容。
- POSIX 下 FakeTOS 目录权限为 0700，签名密钥、元数据数据库和对象文件限制为 0600。
- FakeTOS 明确标记 is_mock=True；Workflow 拒绝任何非 mock AssetStore。没有 TOS SDK、bucket、AK/SK 或网络配置。

## Workflow 素材准备与缓存
- Workflow 默认注入 root/fake-tos 下的 FakeTOS，也允许注入其他结构化 mock AssetStore 供测试。
- 舞蹈视频对象 key 使用 SHA-256：cache/dance/<sha256>。相同内容跨任务复用同一个对象。
- 每个任务的人物合成图使用 jobs/<job_id>/reference-<sha256>.png，任务之间不共享人物图对象。
- 上传成功后把对象 key、hash、大小、MIME、purpose、job_id 和 delete_pending 写入 SQLite asset_objects 表；签名 URL 只存在于内存中的 GenerationRequest，不写数据库、模板或日志。
- 默认 mock URL TTL 为 3600 秒，可配置范围 60 秒至 7 天。该默认值只用于离线模拟，生产 TTL 必须在供应商读取窗口和真实 TOS 账户/区域验证后确定。
- 新增 reconcile_assets：重试待删除任务对象，清理未登记的 jobs/ 上传孤儿和 cache/dance/ 缓存孤儿；有数据库记录的舞蹈缓存保留。

## SQLite schema v3
- SCHEMA_VERSION 升至 3。
- P1 legacy schema 仍走原 P3B 备份和事务式表重建，并在同一迁移中建立 asset_objects。
- P3B schema v2 到 v3 使用纯增量事务创建 asset_objects，不重建 jobs、不改写历史任务。
- asset_objects 记录 content hash、size、MIME、dance_cache/job_input 类型、job 外键和 delete_pending；舞蹈缓存 hash 有唯一索引。
- 新增 v2 -> v3 迁移测试，验证既有 job 和外键保留。

## 对象生命周期与故障恢复
- PollReady、远端明确 Failed/Cancelled、明确 SubmissionRejected、以及 mock reconcile 确认没有提交后，才把任务级人物图标记为 delete_pending。
- SubmissionUnknown、PollUnknown、PollPending、PollUnavailable 和 CancelPending 不清理人物图，避免远端仍可能读取素材时提前删除。
- 对象删除失败时保留 delete_pending，后续 tick 或 reconcile_assets 重试；进程在终态落库后崩溃也能通过数据库状态恢复清理。
- 舞蹈视频缓存长期保留并按内容复用；只有数据库未登记的缓存孤儿才由 reconcile_assets 清理。
- 任务人物图删除后，raw/output 本地文件和数据库 artifact 校验和不受影响。

## 结果下载集成
- Workflow downloading 阶段接入现有 download_to_file。
- HTTPS 结果 URL 必须命中调用方显式提供的精确 host allowlist；默认 allowlist 为空，拒绝未配置的 HTTPS host。
- 保留现有下载器的 HTTPS-only、拒绝重定向、非 200 拒绝、字节数限制、超时、同目录临时文件、原子发布和 SHA-256。
- 下载后执行 FFprobe 检查，再原子移动到 raw/mock.mp4；下载失败只进入本地 downloading 错误，不重新 submit。
- 只有 raw artifact 和 checksum 在 SQLite 中提交后，才清除 attempts.result_uri / result_expires_at。
- 若结果 URL 已过期，可调用 refresh_result_url 对同一 remote_id 重新 poll 获取新 URL；不会创建新 attempt 或重复 submit。
- URL 仍在 SQLite 中时，Workflow.get / CLI status 继续脱敏。

## 测试
新增 tests/engine/test_p3c_asset_store.py，覆盖：
- FakeTOS 上传幂等、重启后签名有效、TTL、签名篡改、过期、路径穿越、不同内容冲突、对象磁盘篡改、symlink source。
- Workflow 请求中的图片/视频使用 FakeTOS HTTPS 形式 URL，下载后 hash 与本地源文件一致。
- 舞蹈视频按 SHA-256 复用，任务人物图互相隔离。
- 远端终态后人物图删除；删除失败后重试；重启后恢复清理。
- SubmissionUnknown 时保留人物图；未登记的任务对象和缓存对象可被 reconcile 清理。
- HTTPS 结果下载 allowlist、拒绝非法 host、失败后本地重试不重复提交。
- 过期结果 URL 可通过同一 remote task 刷新后继续下载，不重复提交。
- 更新 P3B 数据库测试，覆盖 v2 -> v3 增量迁移。
- 当前已完成 CI 结果：Ubuntu Python 3.12 / 3.13 均 128 passed；Windows Python 3.12 / 3.13 均 126 passed、2 skipped（POSIX 权限与 symlink 专测在 Windows 跳过）；macOS Python 3.12 / 3.13 当时仍排队，不能据此宣称六平台全绿。

## 明确未做
- 未连接 BytePlus TOS 或任何真实对象存储。
- 未配置 AK/SK、云凭据或真实 bucket。
- 未上传用户人物图或模板视频到公网。
- 未调用 BytePlus / Replicate 模型 API。
- 未启动 paid mode、未产生模型费用。
- 未合并 main。
