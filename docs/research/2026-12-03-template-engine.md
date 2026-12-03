# 专题一：AI Template Engine
日期：2026-12-03。研究范围：模板定义、素材绑定、创作/复用、输出编排。不继承旧应用架构。研究结论与契约提案待用户评审；没有实施产品代码。

## 1. 原始证据
重新打开 CapCut(2).imazingapp，检查 Container/Library/com.lemon.template/my.template/ 下的两个资源 ZIP 和 template.json.zip/ 下对应配置 ZIP。两个样本的资源包内 template.json 与对应配置包内 template.json 分别字节一致。
- 7373757372579187976：资源包5文件（封面、template.json、2个节拍 JSON、音频），1个 mutable_materials，1个视频轨、1个音频轨，以及滤镜/特效轨。画布720×1280，fps30，duration21159184。无动作迁移配置。仅作为普通时间轴模板对照，不推断其全部创作方式。
- 7637896831220944149：资源包13文件（封面、音频、template.json 和10个附件JSON）；配置包11个文件及1个目录。无参考舞蹈视频本体。画布720×1280，9:16，fps30，duration15092000。
- AI 样本中 mutable_config.mutable_materials[0].id == materials.videos[0].id == tracks 中视频 segment.material_id；音频 segment.material_id 也匹配 audios[0].id。两条 segment 分别引用各自 placeholder_info，故两个 placeholder_infos 不等于两个用户输入槽。视频 segment 的 extra_material_refs 另包含滤镜；音频 segment 引用音效、beats 等。关系数组为空，主要关联实际由 ID 引用表达。
- materials.videos[0].video_algorithm.ai_motion_driven 保存 driver_model_id=dream_actor_2，driver_material_type=video，driver_video_duration=14967，origin_material_type=image、driver_video_path、output_path 等；algorithms[0].type=MotionDriven，prompt为空。注意视频素材的通用 is_ai_generate_content=false，不能只靠该字段判断AI模板。附件 attachment_gen_ai_info.json 的 ai_func_config 也是空列表，不能据此声称不存在生成步骤。
- 视频 segment 的 source_timerange 和 target_timerange duration=15080000，volume=0；音频为15092000，volume=1。时间轴与 driver_video_duration 不是同一单位或时长；模板配置中的视频素材尺寸432×768也不是历史生成任务返回的480×768。不可把任一尺寸当作实测成品。
- 草稿中同一动作模型绑定在 type=photo 的素材上，而已缓存模板的素材 type=video；支持输入照片、输出视频的解释，但未实测完整执行。
- 草稿 attachment_async_tasks.json 的 request_payload 解析后含 exp_move_drive_payload，内部有 model_id、duration_ms、seed、ref（person/human 1个URI、movement 1个URI）；当前记录status=2，无完成结果。另一草稿的图片生成任务有非空 prompt（893字符）、model_name、resources、template_id，status=23。只记录字段，不发布原始文本、素材地址与私人信息。
- attachment_ai_create.json、attachment_gen_ai_info.json 大量空默认值，不能将其认定为创作者发布工作流的证据。原目标三人模板未取得。本轮不是客户端源码分析或联网生成实验。

## 2. 裁决：借鉴 / 简化 / 暂缓
借鉴：可替换输入与固定参考素材分离；AI算法与输入输出绑定；生成视频再进入成品编排；模板包可迁移；素材ID关联；时间单位明确。
简化：一期不复制 CapCut 通用时间轴、私有协议、素材字段全集、历史任务附件、滤镜体系。用显式输入槽、固定资源、单段生成和单音轨表达一条舞蹈流程。任务状态与模板分离，历史任务及用户照片不进入可发布模板。
暂缓：多人布局生成、复杂轨道/关键帧、任意工作流DSL、模板市场和CapCut格式兼容。多人先单独验证模型能力；不得把它视为已解决。

## 3. 最小模板契约提案
template.json 示例（仅说明结构；素材ID是逻辑引用，示例资源未提供）：
```json
{
  "schema_version": 1,
  "template_id": "dance-001",
  "version": 1,
  "name": "Dance 01",
  "inputs": {"person": {"kind": "image", "required": true}},
  "assets": {
    "dance": {"kind": "video", "path": "assets/dance.mp4"},
    "music": {"kind": "audio", "path": "assets/music.m4a"}
  },
  "generation": {
    "kind": "motion_transfer",
    "person": "person",
    "movement": "dance"
  },
  "render": {
    "width": 720,
    "height": 1280,
    "fps": 30,
    "fit": "cover",
    "music": "music"
  }
}
```
一期仅接受一个人物输入槽、一个固定参考视频、可选一个音乐资源。generation.kind 固定 motion_transfer；不需要通用节点图。模型适配器负责将 person 和 movement 转换为官方API参数，模板描述能力而非私有 model_id 或接口URL。执行时冻结实际 provider/model/可用参数（包括随机种子若支持）。模型替换不等于相同质量或复现保证。若未来需要指定模型才能达到模板效果，再加入可选模型约束。
duration 以参考视频实测时长为生成依据；内部统一整数毫秒；保留源帧率/实际时长等探测信息，渲染以实际生成视频为准。一期音乐从0开始，按成片时长裁切；不足部分静音，不默认循环或改速。fit=cover 会裁边，发布预览确认；可选 contain 保全人物。默认输出720×1280、30fps只是候选模板规格，不等于模型原生尺寸；不对动作做插帧承诺。精确卡点、多段裁切等后续按需求增加。

## 4. 生命周期
草稿：作者导入合法授权舞蹈、可选音乐，选择输出比例；预检素材及配置。
预览：提供授权测试照片，创建普通生成任务；审阅真实成片，确认人物和动作、构图、音乐。失败不得伪造预览。
发布：冻结 template_id+version 与 JSON、素材内容哈希（发布清单），原子保存版本；更新时新建版本，禁止原位覆盖。这里的发布仅指本地可复用，不设计平台市场。
使用：选择已发布版本→绑定用户照片→校验→创建 SQLite 任务并冻结模板、输入、模型配置与资源引用→交给执行引擎。模板引擎不直接发起远程请求、不负责轮询、计费或FFmpeg执行。
存储：JSON + 文件系统保存版本包；SQLite 是运行任务状态权威源。模板包可包含 manifest.json、template.json、assets/、可选封面。原始生成结果和用户输入属于任务目录。打包/导入只允许相对路径，禁止路径穿越、符号链接、重复路径、任意远程URL、脚本；限制文件数量及解压体积，核验哈希与素材类型。具体限制在资源/工作流专题确定。

## 5. 边界与验收条件（未执行）
1. 同模板换两张授权人物照片，固定动作与渲染配置不变，输入及任务记录独立。
2. 删除参考素材、错类型、未知配置字段、悬空引用、路径逃逸、素材哈希不匹配：提交远程任务前拒绝。
3. 发布新版不改变旧任务快照；旧版任务可恢复；引用中的素材不得提前清理。
4. 模拟模型返回视频长宽、时长不同于模板目标：保留原始产物，渲染明确处理差异，不把模型输出字段当最终画布。
5. 导出再导入合法模板包，模板定义和素材哈希一致；不携带账号密钥、用户照片和任务状态。
6. 模型不支持某项能力时明确拒绝，不回退为文字提示生成并宣称动作复刻成功。
7. 初始阶段不引入数据库模板副本、通用DAG或额外服务；在需要真实多步骤模板时再扩展契约。
自查：已区分模板/任务、用户槽/内部占位、参考视频/成片、模板能力/模型接口。未做独立专家评审、未执行契约实现测试、未调用付费模型；官方API具体格式及限额留待模型专题核实。

## 6. 结论
推荐用一个小型版本化 JSON 模板驱动固定流程，而非复刻 CapCut 全量编辑项目。研究范围内证据充足，首版设计待确认。下一专题 Workflow Engine：任务阶段、素材上传、远程提交、恢复和重复扣费防护。