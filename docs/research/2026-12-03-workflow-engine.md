# 专题二：Workflow Engine
日期：2026-12-03。研究及设计提案，未实施产品代码。专题一契约待最终评审，暂作为输入假设。
## 1. 复核证据
重新打开 CapCut(2).imazingapp，984 条目。Container/Documents/com.lemon.drafts/<motion-draft>/common_attachment/attachment_clipflow_cache.json 和 attachment_async_tasks.json。
ClipFlow tasks 为按键映射的任务数组；motion 样本 state=2，algorithm_type=-4，node_infos 共5项。ClipflowVideoClipNode=6（response非JSON字符串），UploadNode=6（解析后含tosId、expire），ClipflowRefMaterialUploadNode=6（空对象），AIEffectTaskParamNode=6（解析响应与异步任务 request_payload 解析对象完全相等），RemoteTaskNode=2（空响应）。证明存在节点间数据交接及持久化记录，但不证明状态枚举含义、真实执行顺序、并行策略或重启恢复实现。参考素材节点空响应，不证明实际重新上传。
异步任务 status=2，local_task_id、server_task_id、clip_task_id 均非空，result_payload 和 output_paths 为空，disable_persist=false，failed_from_kill_process=false，pending_polling_interval_ms=5000，expect_cost_time=289160，progress_info三个值均0。不能据此断言远端仍在运行。
历史模板 7637896831220944149 的资源包 attachment_async_tasks.json：status=23、err_code=0、duration=90363、actual_inqueue_time_ms=118、prepare_resource_time=3895、expect_cost_time=127267；有结果对象 output_video 与 algo_req_key，output_paths 为空。耗时字段以名称及上下文解释，不是独立测速。另一图片草稿有异步任务而 ClipFlow tasks=null，不能说所有AI功能都使用同一工作流。
未发布URI、任务UUID、凭据或个人信息。三人目标模板仍未取得。
## 2. 官方接口约束
https://docs.byteplus.com/ja/docs/byteplus-vision/dreamactor-m2-0-api-document
https://docs.byteplus.com/en/docs/byteplus-vision/dreamactor-m2-0-api-document
公开资料：CVSync2AsyncSubmitTask 返回 task_id；CVSync2AsyncGetResult 按 task_id 查询，service identifier dreamactor_m20_gen_video_cvtob。照片可通过base64或URL提供，参考视频必须提供公网可读URL。结果链接有效期1小时，任务可能12小时过期；done还需检查外层业务code、解析resp_data及结果链接。查询状态有in_queue/generating/done/not_found/expired/canceled。未在该模型文档确认幂等键、按本地ID反查、主动取消接口；不能移用其他模型的接口。文档将部分429和500列作可重试，但提交结果不明时仍不能保证重复请求不扣费。
设计新增前置条件：合法参考视频置于对象存储，用有限有效期的签名URL并确保模型读取期间有效；固定资源可重复引用，不要求本机开放公网端口。验证实际供应商可接受签名URL。用户照片优先base64，凭据及签名URL禁止输出日志。未实际开通服务。
## 3. 裁决
借鉴：阶段化执行、任务ID、节点结果、查询时间、进度、错误及持久化。
简化：固定舞蹈流程，Python函数与SQLite状态，不复制ClipFlow通用节点图、不建设通用DAG、消息队列或微服务。
独立职责：Template生成不可变输入快照；Asset提供可用素材；Model适配器负责上传契约、提交/查询及错误语义；Workflow管理生命周期；Render仅处理已验证AI产物。
## 4. 工作流及状态契约
主流程 queued -> preparing -> submitting -> polling -> downloading -> rendering -> succeeded。
preparing 校验快照与文件、准备参考URL；submitting 在发送请求前提交本地事务记录尝试；收到可信远程ID后立即事务写入并进入polling；polling 按next_poll_at查询远程，成功且结果合法才进入downloading；原始视频下载至临时文件，校验后原子改名，记录产物后进入rendering；本地渲染验证后标记succeeded。
异常状态 failed（已明确失败，保存失败阶段及证据）、submission_unknown（请求可能已执行但无可靠任务ID，禁止盲重试）、result_unavailable（任务或结果无法再取回）、cancelled（确认未提交或远端确认取消）。取消请求单独记录cancel_requested；已提交且无法确认远端取消时保持查询/费用记录，不再启动新的生成，不把停止等待冒充取消或退款。可以保留已付费产物供用户取回。
本地deadline超过不代表远端失败；记录超时、提示核对，保留远端ID。查询重试采用有上限退避与抖动、尊重限流及链接/任务时效；默认5秒仅候选起点，实际按供应商配额设置。进度优先报告真实阶段，未提供百分比时不伪造。恢复后优先查询已有远端ID、下载即将失效的结果，不在队列前面盲目启动新任务。
## 5. SQLite与恢复
建议 jobs 保存id、模板版本/快照、输入引用、模型及参数快照、phase、provider_status、remote_id、attempt_id、next_poll_at、attempt_count（按阶段）、cancel_requested、created_at/updated_at、错误分类、原始/最终产物引用、预算预留及费用状态。可以为尝试记录增加一张表，避免覆盖历史远端任务。外部费用未知则标为unknown而非0；不确定提交也计入预算预留直到核对。
一期单机单调度进程，防止多个实例同时恢复；事务比较旧状态后更新（CAS），禁止持有事务等待网络。默认远程在途并发1、配置受供应商限制；本地排队任务不等于云端并发。调度可按时间处理到期任务，不需要一个线程阻塞整个生成过程。SQLite使用本地磁盘，事务耐久配置、备份及恢复方案在实施时验证；文件与DB不具备共同事务，启动时核对临时文件与最终产物。
恢复表：
- queued/preparing：继续预处理；重新检查素材有效期。
- submitting且无可信remote_id：submission_unknown；必须核对上游或用户明确同意承担可能重复费用后另开尝试。
- polling且有ID：查询原任务，绝不重新提交。
- downloading：若已存在匹配且验证通过的原始产物，则继续；否则下载或重新查询获取链接（能否刷新需实测），不可取回则result_unavailable。
- rendering：只重跑本地渲染，使用原始产物；缺失则先尝试恢复下载。
- succeeded：不再执行；产物丢失明确报告，不能自动重付费生成。
- failed：按阶段裁决；明确远端失败后的新生成须经过预算和重试策略许可。
未知状态/非法转换阻断并记录。
## 6. 研究验证与验收
实际执行了临时SQLite模拟：插入6条任务（queued/submitting/polling/downloading/rendering/succeeded），重新打开连接，检查submitting无ID归类submission_unknown，其他阶段和远端ID保持；同一queued记录连续两次条件更新，影响行数1和0。通过。仅验证本地状态归类及条件更新，不是并发压测、真实崩溃注入、真实文件恢复或模型测试；没有修改仓库产品代码。
实施验收需覆盖：准备阶段断电；发出提交请求后丢响应；收到ID但事务前断电；轮询429/网络异常；业务失败但HTTP200；done但无有效结果；过期链接和任务；下载中断；改名后DB未提交；渲染失败；取消与提交竞争；重复启动调度；预算预留与实际费用核对。必须证明本地重试不会额外发起模型生成；不能承诺远端 exactly-once。
## 7. 结论及未决
推荐固定阶段状态机+SQLite+单调度进程。对象存储的远端可读性是新增设计要求，并非改变已确认的本地文件系统职责；服务商、费用和生命周期待资源专题确定。没有真实推理、没有验证账户、未完成独立专家评审。下一专题Model Engine：接口能力、供应商差异、鉴权与错误契约、模型实测计划。