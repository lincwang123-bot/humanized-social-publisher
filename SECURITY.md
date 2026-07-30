# Security

## 登录态属于高敏感数据

浏览器档案中包含 Cookie、Local Storage 和其他登录凭据，安全级别等同于密码。

- 不要把 `config.yaml`、`storage/`、浏览器档案、截图、运行日志或真实发布素材提交到 Git。
- 每个平台的每个账号必须使用独立 `profile_dir`。
- 不要通过网盘、聊天工具或 issue 上传浏览器档案。
- 发现泄漏时，应立即退出相关平台会话、修改密码并重新登录。

仓库已默认忽略上述目录，但 `.gitignore` 不是安全边界。提交前仍应运行：

```bash
./run.sh sanitize-check
git status --short
```

## 合规边界

本项目不绕过验证码、短信验证、CAPTCHA、设备验证或平台权限，也不保证规避平台风控。网页结构、平台规则和账号权限可能随时变化。使用者应遵守目标平台的服务条款，并优先使用平台官方开放接口。

## 报告漏洞

请通过 GitHub Security Advisory 私下报告安全问题，不要在公开 issue 中附带账号、Cookie、手机号、截图或真实发布内容。
