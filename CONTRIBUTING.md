# 贡献指南

感谢你考虑为 sadscn-website-forum- 做出贡献。

## 开始之前

- 先搜索已有的 Issue 和 Pull Request，避免重复工作。
- 较大的改动建议先开 Issue 讨论方案，再开始实现。
- 不要在 Issue、PR、提交记录或代码中写入令牌、密码、私钥等敏感信息。

## 工作流程

1. Fork 本仓库（或由维护者直接创建分支）。
2. 从默认分支创建自己的分支。
3. 完成修改，并按下方“本地检查”验证。
4. 提交 Pull Request，说明改动目的、实现方式和测试情况。

## 本地检查

```bash
python verify.py
python verify_ops.py
python check_docs.py
```

## 提交与 PR 约定

- 提交信息保持简洁清晰，说明做了什么以及为什么。
- 一个 PR 尽量聚焦一件事，避免混入无关的格式化或重构。
- PR 描述中请关联相关 Issue，并列出已执行的检查。
- 新增或修改用户可见行为时，请同步更新 README 或相关文档。

## 许可证

向本仓库提交贡献即表示你同意按本仓库 [LICENSE](LICENSE) 中的许可证授权你的贡献。