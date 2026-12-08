# Attest

[English](README.md) | 简体中文

Attest 在独立的 Docker 容器中验证代码改动。每次运行时，Attest 从产品镜像启动容器、应用改动，再让模型按验收标准检查产品。模型可以操作页面、调用 API、查询数据库和日志。Attest 会记录检查结果，报告中的结论可以追溯到证据。

[观看中文项目介绍（MP4）](docs/examples/video_v1.mp4)

## 运行演示

准备 Python 3.12 或更新版本、[uv](https://docs.astral.sh/uv/)、Node.js 22.19 或更新版本，以及正在运行的 Docker Engine 或 Docker Desktop。你还需要一个支持工具调用的 OpenAI 兼容模型。

在 Attest 源码目录运行以下命令。

```sh
uv sync --locked
(cd pi && npm ci)
uv run attest check-profile profiles/demo/profile.yaml --task profiles/demo/tasks/priority-order.yaml
sh profiles/demo/image/build.sh
```

演示是一个包含四条合成数据的任务队列。网页和 API 都应按优先级从高到低排序。同一优先级内按任务 ID 升序排列。

用 `ATTEST_LLM_MODEL` 指定模型 ID。使用 OpenAI 时，通过 `ATTEST_LLM_API_KEY` 或 `OPENAI_API_KEY` 提供密钥。使用其他兼容服务时，再用 `ATTEST_LLM_BASE_URL` 指定 API 基础地址。按服务要求保留 `/v1`，并在环境变量中提供所需的密钥。

先验证正确的修复补丁。预期结论为 `passed`，退出码为 0。

```sh
uv run attest run --profile profiles/demo/profile.yaml \
  --task profiles/demo/tasks/priority-order.yaml \
  --patch profiles/demo/drills/priority-order-fix.patch --no-notes
```

再用相同标准验证回归补丁。这个补丁把优先级顺序排反，预期结论为 `failed`，退出码为 1。

```sh
uv run attest run --profile profiles/demo/profile.yaml \
  --task profiles/demo/tasks/priority-order.yaml \
  --patch profiles/demo/drills/priority-order-regression.patch --no-notes
```

每次运行都会打印 `report.md` 的路径。执行 `uv run attest serve` 后，在 [本机运行记录](http://127.0.0.1:8787) 查看报告和证据。运行期间也可以在界面中查看容器里的浏览器。界面没有登录功能，请保持监听本机回环地址。

我们用 Docker 和 GLM-5.3 验证了这两个场景。[修复报告](docs/examples/fix/report.md) 确认了正确的排序，[回归报告](docs/examples/regression/report.md) 记录了排反的结果。两份报告都附有当次运行的 API 证据和截图。

## 接入自己的产品

先阅读[产品接入指南](docs/adapting-a-product.md)。准备一个产品镜像和一份 YAML 产品配置，用来定义如何启动产品、应用改动和检查就绪状态。Attest 支持验证本地产品工作区中的某个提交，也支持直接验证补丁。你可以在任务文件里写验收标准，或者通过 `--mr-description` 传入合并请求的说明。

| 退出码 | 结论 | 含义 |
| --- | --- | --- |
| 0 | `passed` | 满足作者给出的验收标准，且覆盖了改动影响的行为。 |
| 1 | `failed` | 某项检查失败，或发现了足以判定失败的问题。 |
| 2 | `incomplete` | 必做的检查或改动影响范围还没有覆盖完整。 |
| 3 | `error` | 运行过程中出现错误，验证未能完成。 |
| 4 | `unconfirmed` | 基于模型拟定的验收标准，已执行的检查通过。验收标准仍需确认。 |

Attest 提供辅助验收结论。验证时，配置的模型服务会收到相关代码差异、任务说明和工具返回结果。本地的 `runs/` 目录可能保存源码片段、日志和截图。分享结果前请参阅[安全说明](SECURITY.md)。

## 开发

运行 `uv run pytest` 执行 Python 单元测试。[贡献指南](CONTRIBUTING.md) 介绍代码目录和验证流程。[LICENSE](LICENSE) 和 [NOTICE](NOTICE) 记录了项目许可证及第三方组件的许可。
