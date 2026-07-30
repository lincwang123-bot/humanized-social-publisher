# Contributing

欢迎提交适配修复、测试和文档改进。

1. Fork 仓库并创建分支。
2. 不要提交真实账号、Cookie、绝对用户路径、截图、数据库或媒体文件。
3. 安装开发依赖并运行测试：

   ```bash
   python3 -m pip install -r requirements-dev.txt
   python3 -m unittest discover -s tests -v
   ./run.sh sanitize-check
   ```

4. Pull request 里说明测试平台、页面版本和是否涉及最终“发布”按钮。

请勿提交验证码绕过、指纹伪装、平台限制规避或批量骚扰功能。
