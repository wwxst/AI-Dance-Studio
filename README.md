# AI Dance Studio

版本：`0.2.0`（代码复核修正版）

基于 FastAPI + 原生前端 + SQLite 的 AI 舞蹈视频生成 MVP。通过 Sub2API 中转站调用 Grok Imagine 视频 API。

## 当前版本能力

- 单人照片跳舞：照片 + 文本舞蹈描述，调用 `POST /v1/videos/generations`，模型默认 `grok-imagine-video-1.5`。这是提示词驱动的生成，不是逐帧复刻某条舞蹈视频。
- 三人群舞：三张照片作为 `reference_images`，调用 `POST /v1/videos/generations`。Grok 1.5 reference-to-video 最高支持 720P；多人动作同步和身份稳定仍需实测。
- 参考视频人物替换：前端展示为待验证功能。Grok 官方公开 Video Editing API 当前文档确认的是视频 + prompt，没有确认照片身份参考输入，因此本版本禁用该功能。
- 查询任务：`GET /v1/videos/{request_id}`。
- 下载结果：从任务结果中的 `video.url` 下载并保存到本地；如果本地下载失败，临时使用上游 URL。Sub2API README 没有列出 `/videos/{request_id}/content`，所以本版本不依赖该未确认路径。
- 价格估算：按用户提供的 Sub2API 截图设置，默认图片 ¥0.10/张；视频 480P ¥0.10/秒、720P ¥0.15/秒、1080P ¥0.20/秒。这里只是前端估算，不是 Sub2API 实时账单。

## 1. 配置 Sub2API

复制环境变量文件：

```bash
cp .env.example .env
```

本地运行会通过 `python-dotenv` 自动读取项目根目录的 `.env`；Docker Compose 则通过 `env_file` 注入环境变量。

填写：

```env
SUB2API_BASE_URL=https://你的中转站域名/v1
SUB2API_API_KEY=sk-你的API密钥
GROK_VIDEO_MODEL=grok-imagine-video-1.5
GROK_VIDEO_EDIT_MODEL=grok-imagine-video
```

注意：

1. API Key 必须是 Sub2API 控制台创建的用户 API Key，不是 Sub2API 管理员密钥。
2. 这个 Key 所属分组必须路由到 Grok，并开启图片/视频生成权限。
3. 不要把 API Key 放到前端代码、浏览器或 Git 仓库中。
4. 模型名称以你中转站模型广场实际可用名称为准。如果中转站给出的模型别名不同，修改 `.env`。

## 2. 本地运行（Windows / macOS / Linux）

建议 Python 3.11 或 3.12。

```bash
python -m venv .venv
```

Windows PowerShell：

```powershell
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

macOS / Linux：

```bash
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

浏览器打开：<http://127.0.0.1:8000>

API 文档：<http://127.0.0.1:8000/docs>

## 3. Docker 部署

```bash
docker compose up -d --build
```

浏览器访问 `http://服务器IP:8000`。生产环境应在前面配置 HTTPS 反向代理。

## 4. 会话隔离、上传和素材处理

当前单人/三人功能都使用人物照片输入。后端会先校正 EXIF 方向、缩放到最长边 1536px，并压缩为 JPEG，再以 base64 data URI 发送给 Grok，避免三张手机原图造成过大的 JSON 请求体。当前照片生成功能不要求服务器有公网地址。

`PUBLIC_BASE_URL` 仅为未来需要由上游读取视频参考素材的场景预留；当前“参考视频人物替换”尚未启用。若设置该变量，`/uploads/` 会公开提供随机文件名素材 URL，请使用 HTTPS，并确保上传目录持久化。

浏览器端使用 HttpOnly 会话 Cookie 隔离素材预览和生成任务；最近任务、任务状态、预览和下载均按会话隔离。生成接口按来源 IP 执行每小时次数限制。注意：这不是完整账号系统，清除浏览器 Cookie 后无法找回匿名会话中的任务。
## 5. 接口说明

- `GET /api/health`：服务健康检查。
- `GET /api/config`：公开模型和价格配置（不返回密钥）。
- `POST /api/uploads`：上传图片素材。
- `POST /api/jobs`：创建生成任务。
- `GET /api/jobs/{id}`：查询任务状态。
- `GET /api/jobs`：当前匿名会话的最近任务列表。
- `GET /api/jobs/{id}/download`：下载生成视频。
- `GET /api/jobs/{id}/media`：会话校验后的视频在线播放。
- `GET /api/assets/{id}/preview`：会话校验后的素材预览。

创建单人任务示例：

```json
{
  "mode": "single_dance",
  "asset_ids": ["上传接口返回的asset id"],
  "dance_style": "shake_it_off",
  "duration": 10,
  "resolution": "720p"
}
```

创建三人群舞示例：

```json
{
  "mode": "group_dance",
  "asset_ids": ["左侧照片asset id", "中间照片asset id", "右侧照片asset id"],
  "dance_style": "shake_it_off",
  "duration": 10,
  "resolution": "720p"
}
```

## 6. 当前已知限制（务必先读）

- 单人照片转视频是按文字提示生成舞蹈动作，不是严格复刻某条舞蹈参考视频的逐帧动作。单人 image-to-video 输出比例跟随源照片，界面已提示建议上传竖版全身照。
- 三人群舞使用 `reference_images` 引导人物身份和位置；Grok 1.5 reference-to-video 最高支持 720P，模型可能出现人物串位、不同步或外貌漂移，需要实际测试。
- Grok 官方视频编辑模型 `grok-imagine-video` 的源视频最长约 8.7 秒，且公开编辑接口只确认视频和文本提示输入；照片人物参考替换没有得到官方文档确认。因此第三种“参考视频 + 照片替换人物”在 UI 中暂时禁用。
- 当前已实现匿名会话隔离、上传格式签名检查和按 IP 的基础生成频率限制，但仍是 MVP：不含正式用户注册、支付、积分账本、内容审核后台、对象存储生命周期、多实例任务队列和管理员后台。不要未经进一步加固直接作为大流量公网服务。
- 生产环境仍需增加正式账号体系、支付与积分账本、分布式任务队列、对象存储、隐私删除、日志脱敏、成本核对、备份、反向代理可信 IP 配置和监控告警。

## 7. 计费提示

前端的“预计成本”只根据 `.env` 中的截图费率计算：时长 × 每秒价格。它不是中转站账单接口，也不代表每次生成都按相同规则扣费。图片生成费率目前仅展示，项目尚未开放生图功能。应以 Sub2API 后台真实用量记录为准。

## 8. 技术依据

- Sub2API Grok 媒体路由：`/v1/images/generations`、`/v1/videos/generations`、`/v1/videos/edits`、`/v1/videos/{request_id}`。
- Grok Image-to-Video：`image` 输入可以是公开 URL 或 base64 data URI；输出比例跟随输入图片。
- Grok Reference-to-Video：使用 `reference_images`，可通过 `<IMAGE_0>` 等引用图像；Grok 1.5 最多14张参考图、最长15秒、最高720P。
- Grok Video Editing：源视频最长约8.7秒，使用视频 + prompt 编辑；该能力不等于照片人物替换。
