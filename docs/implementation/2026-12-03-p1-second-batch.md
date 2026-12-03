# P1 第二批：离线完整生成闭环与本地恢复
基线 7c9234c。新增 render.py，更新 workflow.py/model.py/cli.py 与测试。
- FakeProvider 仍是独立SQLite模拟服务；新lookup仅用于人工主动核对本地模拟请求。一条匹配记录恢复原ID；无ID且模拟服务无记录时确认拒绝；多条或已有ID不匹配时拒绝解锁。记录resolutions审计。不能把此机制直接用于未提供反查能力的真实API。
- 下载阶段在核对模拟服务记录及参考图指纹后，使用FFmpeg生成带洋红标识条的1秒静态720×1280/30fps H264视频，并非下载云端文件或人物舞蹈。原始与成品路径为raw/mock.mp4、output/mock.mp4；数据库mock=1，quality_status=pending。
- 渲染使用已规范化模拟视频，原声关闭，可选音乐源起点/延迟、按视频时长裁切及补静音、AAC，检查格式/帧数/时长/音轨、完整解码；保存前临时文件校验及替换。原始/最终产物SHA256入artifacts表，result取回时重新核验；发现缺失或变化拒绝返回，当前不自动修改历史succeeded状态。
- 本地阶段错误保留阶段和错误，等待retry-local；取消后保全原始产物，暂停渲染，明确恢复后仅重跑本地步骤。没有自动重新发起生成。暂时没有真正的下载网络协议、通用几何/VFR处理、真实金额预算、自动孤儿清理、文件/DB断电耐久保证、真实取消API或正式模板发布。P1仍仅允许FakeProvider。
- CLI新增enqueue ROOT VERSION PHOTO、tick ROOT、status ROOT JOB、cancel ROOT JOB、reconcile ROOT JOB、retry-local ROOT JOB、result ROOT JOB。tick一次执行一个阶段；当前正常任务四次tick到succeeded。无后台守护进程。
验证：Linux Python3.13.5、FFmpeg7.1.5，python -m pytest -q，50 passed in 20.41s。原43个测试（调整2个原断言到新的终点）+7个新增测试，覆盖模拟请求匹配/确认未提交、下载和渲染注入故障重试、取回成品损坏拒绝、取消保全原始视频、三人参考图与音乐端到端、CLI。真实FFmpeg合成，不含真实AI生成。此前两项进程退出测试继续通过；本轮未注入下载/渲染过程实际崩溃或断电。未测试Windows/macOS/Python3.12；无独立评审。旧代码/main不改，无API调用、费用或用户素材上传。
下一步P2：通用媒体规格与时间戳处理、真实下载接口契约、文件/DB故障注入、真实模型适配前的安全及三平台验收；不以模拟结果批准正式模板。
