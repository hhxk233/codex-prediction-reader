# Codex 输入预测读取器

一个给 Windows 版 Codex 用的实验性 Skill。它在回复结束后读取输入框里的灰色建议，把识别文字和输入框局部图放进一份本地 HTML 报告。你可以用它观察 Codex 预测你会追问什么，或检查上一轮遗漏了什么。

**只读，单次运行。** 不按 Tab，不替你发送消息，也不把预测当作你的授权。非官方项目。

## 安装

已实测的环境为 Windows、Microsoft Store 版 Codex 26.1218.14179.0、浅色主题、150% 显示缩放、Python 3.12、Windows PowerShell 5.1 和 Windows 简体中文 OCR。需要 Git 和可在 Codex 中运行的 Python。请在 PowerShell 中运行以下命令。

```powershell
$homeDir = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }
$dest = Join-Path $homeDir 'skills\codex-prediction-reader'
if (Test-Path -LiteralPath $dest) { throw '技能目录已存在，请先检查已有版本。' }
git clone https://github.com/hhxk233/codex-prediction-reader.git $dest
if ($LASTEXITCODE -eq 0) { python -m pip install -r (Join-Path $dest 'requirements.txt') }
```

也可以从 [Releases](https://github.com/hhxk233/codex-prediction-reader/releases) 下载 ZIP。解压后确保 `skills\codex-prediction-reader\SKILL.md` 直接位于技能目录中，再用同一个 Python 安装 requirements.txt 中的依赖。

## 第一次使用

在启用了输入预测的本地对话中发送下面的请求。如果技能列表还没刷新，请重启应用。

> 用 $codex-prediction-reader 在这条回复结束后采样一次，把本地报告链接给我。不要接受或发送预测。

1. 保持一个未最小化的 Codex 主窗口，停留在这条对话，暂时不要输入。
2. 回复结束后打开报告。等待中的页面每三秒刷新一次。脚本默认最多等待 150 秒，其中回复结束后最多再等 30 秒，最多采样五次。
3. 对照局部图和识别文字。需要 Codex 帮你核对时，发一句「看看刚才的报告」。已发出的消息不会被追溯还原为预测。

## 如何解读

| 结果 | 含义 |
| --- | --- |
| 识别出 Tab 标记 | 找到了可能的候选文字，仍要检查 OCR 错字。 |
| 只识别出灰字 | 有些界面不显示 Tab。请以局部图为准。 |
| 占位提示、未匹配、超时 | 没有拿到可核对的预测。每轮都可能没有建议。 |
| 深色文字、切换对话 | 跳过或停止，避免把正在编辑的内容当作预测。 |

一次真实测试中，报告在回复结束约五秒后保存了灰字，后续发出的中文问题与识别结果逐字一致。该样本没有 Tab 标记。这只验证了一次读取，无法据此推断预测准确率。

## 工作原理与隐私

脚本用本机的对话编号和回复编号匹配客户端日志中的预测事件，检查最近保存的对话路由，在内存中读取应用窗口画面，定位输入框，并用 Windows OCR 识别文字。即时检查模式只检查当前画面，不等预测事件。

脚本本身不联网。报告可能含有私人文字及输入框局部原图，分享前请检查内容。让助手读取报告时，相关内容会进入对话上下文。窗口定位、草稿过滤和路由检查都有可能误判，尤其是在切换对话、改变缩放或应用更新时。请勿在涉及敏感信息的窗口中使用。

该版本依赖客户端的本地日志、状态文件和浅色界面布局。未验证深色主题、其他平台、云端对话及其他版本。无后台常驻服务。如需运行离线测试，在仓库根目录执行 `python -m unittest discover -s tests`。
