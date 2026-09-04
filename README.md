# humanized-social-publisher

> 联系方式 / Contact：X [@superwang](https://x.com/superwang) · Telegram [@lincwang](https://t.me/lincwang)

一个本地运行、面向智能体配置的中文自媒体分发助手。它用可观察的浏览器流程，辅助完成小红书、抖音和视频号的素材上传、表单填写、定时队列与多账号切换。

默认只把内容填好，最后一步由用户确认。项目不提供验证码绕过、指纹伪装或风控规避，也不承诺平台页面长期稳定。

## 为什么做这个项目

很多分发脚本能“点按钮”，但真正危险的是：

- 同平台多个账号共用登录态，内容发错号；
- 用户重复点击后产生多个相同任务；
- 页面没加载好就连续跳转或刷新；
- 没检查标题、素材和封面就进入发布页；
- 把 Cookie、绝对路径、真实账号或素材一起提交到仓库。

这个项目把这些问题作为默认约束，而不是事后补救。

## 已实现

- 首次配置向导：平台、账号数量、账号别名、内容目录、时区、默认发布时间均可自定义。
- 智能体接入协议：仓库内置 `AGENTS.md`，要求智能体先配置、体检、逐账号登录，再处理发布。
- 多平台多账号：小红书、抖音、视频号都按账号键选择，每个账号强制独立 `profile_dir`。
- 身份校验：可用创作者页昵称或账号 ID 配置 `identity_hint`；不匹配时在上传前停止。
- 发布包预检：检查平台、素材、封面和账号路由。
- 自定义排期：CLI 可指定任意未来本地时间，面板支持批量排期。
- 幂等去重：相同内容 + 平台 + 账号会生成指纹，重复入队会被拒绝，近期已发布内容会被跳过。
- 串行执行：同一平台同一时间只允许一个浏览器任务，避免账号会话互相干扰。
- 导航节流：相同页面不重复跳转，单次任务刷新次数有上限，并带退避。
- 安全限额：每日账号上限、平台上限、最小间隔和静默时段均可配置。
- 失败可恢复：支持查看、取消和重试任务。
- 提交前脱敏检查：拦截本地配置、用户绝对路径、常见密钥和手机号模式。
- 本地可视化面板：查看内容库、任务队列和执行状态。

## 支持范围

| 平台 | 代码 | 素材 |
|---|---|---|
| 小红书 | `xhs` | 图片或视频 |
| 抖音 | `douyin` | 视频；可附竖封面和 4:3 横封面 |
| 视频号 | `channels` | 视频优先，按网页能力支持图片 |

平台创作者后台会改版。选择器适配属于尽力而为，重要账号应长期保留人工确认。

## 上传过程如何“拟人化”

这里的“拟人化”指上传前后的浏览器交互采用更接近真人操作的节奏，而不是把一组点击压缩成固定间隔的机械脚本：

- 每次任务会生成不同的会话节奏，包括整体快慢、停顿倾向、操作谨慎度等，避免所有任务使用完全相同的时间序列。
- 页面打开后先等待主要内容加载，再按配置加入阅读停顿、轻微滚动和鼠标移动；不会一进入页面就连续点击。
- 点击前会先把控件滚动到可见区域，鼠标沿带随机弧度的轨迹移动到控件内不同位置，并可出现轻微过冲后修正。
- 标题和正文默认逐字输入，速度会随字符、标点和输入段落变化；可选开启低概率错字后退格修正。输入完成后会读取页面内容核对，不一致就停止后续发布。
- 选择素材前会加入短暂停顿；文件交给网页上传控件后，再按页面处理节奏等待，并随机执行观察、轻滚或移动鼠标等动作。
- 多个后台任务之间也可配置随机间隔，配合平台与账号的每日上限、最小发布间隔和静默时段，避免任务无间隔连发。

这些节奏都可以在 `config.yaml` 的 `human` 部分调整：

```yaml
human:
  type_delay_ms: [45, 120]
  pre_click_ms: [200, 600]
  step_pause_ms: [400, 1200]
  after_upload_ms: [1500, 3500]
  between_jobs_sec: [180, 600]
  mouse_wander: true
  mouse_overshoot: true
  read_scroll: true
  text_input_mode: type
  typo_rate: 0.0
  realism: 0.7
  randomness: 0.8
```

需要明确：文件传输仍由平台网页的上传控件完成，项目不会伪造上传速度，也不会隐藏自动化特征、伪装设备指纹或绕过验证码和平台风控。“拟人化”主要用于减少固定时序带来的脆弱性，让整个流程更容易观察、暂停和排障，不代表账号不会触发平台校验。

## 快速开始

要求 Python 3.10+。

```bash
git clone https://github.com/lincwang123-bot/humanized-social-publisher.git
cd humanized-social-publisher

./install.sh
./run.sh setup
./run.sh doctor
./run.sh accounts
```

如果你在 Codex、Claude Code 或其他编程智能体中打开仓库，可以直接说：

> 请按 AGENTS.md 帮我完成首次配置。先不要发布，配置完成后只做 doctor 和逐账号登录。

## 登录多个账号

向导会为每个账号生成唯一账号键和独立档案。不要在同一档案里退出 A 再登录 B。

```bash
./run.sh login xhs --account xhs_main
./run.sh login douyin --account douyin_main
./run.sh login channels --account channels_main
```

登录态保存在 `storage/profiles/`，只存在本机，安全级别等同密码。它不会被 Git 跟踪。

## 发布包格式

```text
content/my-post/
├── post.json
└── media/
    ├── video.mp4
    ├── vertical-cover.png
    └── horizontal-cover.png
```

`post.json` 示例：

```json
{
  "platforms": ["xhs", "douyin"],
  "title": "你的标题",
  "body": "分别适配平台的发布文案",
  "tags": ["效率工具", "内容创作"],
  "account_keys": {
    "xhs": "xhs_main",
    "douyin": "douyin_main"
  },
  "cover": "media/vertical-cover.png",
  "schedule_at": null
}
```

先只读检查：

```bash
./run.sh inspect --post content/my-post
```

## 安全模式发布

首次使用任何账号时，只上传和填写，不自动点击最终发布：

```bash
./run.sh publish \
  --platform douyin \
  --account douyin_main \
  --post content/my-post
```

项目会打开可见浏览器，用户可以核对账号、标题、封面和素材。配置中的 `identity_hint` 不匹配时，流程会在上传前停止。

自动最终提交必须显式提供两层参数，并建议只在已验证账号上使用：

```bash
./run.sh publish \
  --platform douyin \
  --account douyin_main \
  --post content/my-post \
  --auto-confirm \
  --acknowledge-risk
```

## 自定义时间和后台队列

```bash
./run.sh schedule \
  --platform xhs \
  --account xhs_main \
  --post content/my-post \
  --at "2026-08-01T19:45"

./run.sh jobs
./run.sh serve
```

`schedule` 默认仍是人工确认模式。若要让到点任务尝试最终提交，需要额外使用 `--auto-publish --acknowledge-risk`，并为账号配置可核验的 `identity_hint`。

任务维护：

```bash
./run.sh cancel 12
./run.sh retry 12
./run.sh retry 12 --at "2026-08-02T10:30"
```

## 本地面板

```bash
./run-ui.sh
```

然后打开 [http://127.0.0.1:8766](http://127.0.0.1:8766)。面板只监听本机，不建议直接暴露到公网。

## 配置说明

首次向导生成的 `config.yaml` 不会提交。完整示例见 `config.example.yaml`。

关键安全项：

```yaml
safety:
  require_manual_confirm: true
  require_account_identity_match_for_auto: true
  max_posts_per_account_per_day: 2
  min_interval_minutes: 60
  dedupe_window_hours: 72

browser:
  navigation_cooldown_sec: 8
  max_refreshes_per_session: 2
```

`human` 配置控制输入、点击和等待节奏，目的是降低固定定时序列的脆弱性、方便观察和排障。它不是反检测功能。

## 隐私与脱敏

提交代码前运行：

```bash
./run.sh sanitize-check
git status --short
```

仓库默认忽略：

- `config.yaml`
- `storage/` 和所有浏览器登录档案
- `inbox/`、`outbox/`、日志、截图、SQLite 数据库
- 用户媒体文件

详见 [SECURITY.md](SECURITY.md)。

## 测试

```bash
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
python -m ruff check .
./run.sh sanitize-check
```

## 重要边界

- 优先使用平台官方开放接口；本项目适用于官方接口未覆盖的本地辅助流程。
- 不要绕过 CAPTCHA、短信验证、设备验证、地区限制或账号权限。
- 不要用于垃圾信息、未经授权的批量账号操作或侵权内容。
- 页面结构和平台规则可能变化，自动最终提交始终有误发风险。
- 浏览器档案隔离不能隐藏同一设备、网络或自动化特征，也不能保证账号安全。

## License

[MIT](LICENSE)
