# P3E：付费接入离线实现与 API 申请准备

日期：2026-12-04

## 当前边界

P3E 实现了真实 TOS SDK 适配、显式付费模式、每任务金额审批、累计本地预算、账户/数据目录隔离、真实结果下载/渲染及命令行入口。未开通或访问实际账户，未调用真实模型，未上传用户素材，未产生模型费用。P3F 的真实模型质量验证不属于离线测试。

## 实现与验证

- 使用官方 tos SDK（依赖范围 tos>=2.8.0,<3），HTTPS、内容 SHA-256、禁止覆盖、HEAD 元数据核对、GET 预签名、列表分页和幂等删除。未开通云端私有 Bucket，不自动创建 Bucket。实际权限与签名可读性需联调。
- SQLite schema v4 增加 paid_approvals 表，保留已有数据。每个数据根目录绑定模拟/付费模式，付费根目录还绑定模型账户标识和对象存储位置。不在同一个目录混用两种模式。
- 付费任务要求冻结模板 approved_model 与 DreamActor 接口一致；显式 --paid-mode、累计预算和每任务审批三者缺一不可。预估按参考视频时长×公开单价计算，金额用整数 micro-USD。
- 无明确提交结果时保留费用审批及任务记录，禁止自动重发；完成后可按真实账单人工核对实际费用。审批预算不是供应商强制限额，可能有超额、税费、存储及流量费用。
- 本地素材规格、审批和预算在上传前检查；签名 URL 不进入普通状态输出。真实结果文件命名 provider.mp4，模拟结果保持 mock.mp4。
- 对真实对象存储，只清理本引擎明确记录且任务终态的临时人物对象；未登记对象只报告，不自动删除。专用私有 Bucket 仅供本实例使用。
- 修复取消任务时重复拿调度锁导致 submission_unknown 的回归，并修复取消与准备阶段的状态竞争、未返回轮询间隔时的默认处理。
- 真实适配器的端到端测试使用注入的合成 SDK 响应与本地视频字节，验证请求、费用闸门、排队/生成/下载/渲染、未知提交防重、结果 URL 脱敏及账户隔离。
- 已核实修复版 4832182 的六平台 CI 全部通过（Run 47325957539）。后续含 CLI/端到端用例的代码以最新分支 CI 为准，不把尚未完成的矩阵标为成功。

## 申请 API

1. 打开 https://console.byteplus.com/ai/overview ，注册 BytePlus 账号，在 Vision AI 开通 DreamActor M2.0（不是 ModelArk / Seedance）。
2. 在 IAM 创建专用用户及 AccessKey（AK/SK），授予所需 Vision AI 权限。官方 IAM 文档：https://docs.byteplus.com/en/docs/byteplus-vision/vision-ai-iam-policy 。
3. 开通 TOS，创建专用私有 Bucket，禁用公开读和版本保留（如启用版本控制需另行制定旧版本删除策略）。仅授予该 Bucket 所需读/写/列举/删除权限。记录真实公网 endpoint（只填主机名）、区域、Bucket 名称和 TOS AK/SK。不要把密钥写入代码、Git 或聊天。
4. 先在账户中核对 DreamActor 可用区域、真实费率、配额和付费方式，确认 720×1280 竖图和 HTTPS 结果 URL 支持。官方说明：https://docs.byteplus.com/en/docs/byteplus-vision/dreamactor-m2-0-api-document 。
5. 安装 Python 3.12/3.13、FFmpeg/FFprobe 和 `python -m pip install -e ".[test,byteplus]"`。按根目录 .env.byteplus.example 中的变量名设置本地环境变量（CLI 不自动加载文件）。账户标识填稳定的非密钥标识。

## CLI 首次联调说明（当前没有授权真实执行）

命令前缀为 `python -m ai_dance_studio.cli`。模拟模式和付费模式必须用独立数据根目录，建议分别为 .data/mock 与 .data/paid。

先执行以下仅本地的配置检查（不会调用任何云服务）：

```
python -m ai_dance_studio.cli preflight-paid .data/paid --paid-mode --paid-budget-microusd 2000000
```

示例预算 2 USD，仅作演示，不是用户已批准的费用。每次调用付费 CLI 命令均需显式传入 --paid-mode 和 --paid-budget-microusd；真实生成仅在已审批任务的 tick 中发生。真实 TOS 上传/查询/清理也可能产生存储或流量费用。先审核输入与审批金额再运行。

准备模板 approved_model：

```json
{
  "provider": "byteplus",
  "model": "dreamactor_m20_gen_video_cvtob",
  "api_version": "2024-06-06",
  "region": "ap-singapore-1",
  "parameters": {"cut_result_first_second_switch": false}
}
```

将模板 freeze 或 import 到 .data/paid/templates。enqueue 需要 --approved-cost-microusd；tick 只执行一个到期操作。status 输出脱敏状态；paid-budget 查看本地预算；record-cost --actual-cost-microusd 根据供应商账单人工核对；refresh-result-url 只查询原任务，不重做生成；retry-local 只重试本地下载/渲染。

首次真实返回的 HTTPS CDN 主机需从状态 result_host 读取并核对供应商所有权，然后配置 BYTEPLUS_RESULT_HOSTS（精确主机名，不允许通配符）；如未配置则下载会停在 downloading，核实后用 retry-local 恢复。若服务仅返回 HTTP，则不得降级为明文下载，需与 BytePlus 确认安全方式。不得因此重新提交付费任务。

## P3F 真实验收

使用经授权的图片及舞蹈参考视频，先测试单人 5 秒；通过后测试单人 10 秒、三人复制图+单人参考、三人复制图+三人参考（各 5 秒），再按结果选择重复对照与首秒裁剪开关比较。按官方标价 0.05 USD/输出秒与合计约 35 秒估算模型费约 1.75 USD，实际账单以账号报价、输出时长、扣费规则及税费为准。真实测试需明确逐项批准，不在 CI 执行。

记录任务ID、耗时、输出时长/分辨率/帧率、实际费用、人物数量、身份保持、同步、肢体完整性及音乐相位。模拟结果不能作为模型质量证据。

当前仍需实际账号验证：服务权限、TOS 真实读写与签名 URL 可达性、竖图接受范围、输出 CDN 协议/主机、实际账单、单人及多人生成质量。取消语义未确认，继续查询原任务而不承诺取消或退款。默认不触网，不合并 main。
