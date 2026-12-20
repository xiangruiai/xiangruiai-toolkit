# 电商美工

把商品原图交给能读写本地文件、运行脚本的 Agent，说一句“抠图”，就能得到纯白主图、透明图和原尺寸透明底稿。也可以指定桌面文件或整个商品文件夹。处理时保留原件。

## 发给 Agent 的安装口令

> 请从 https://github.com/xiangruiai/xiangruiai-toolkit 只安装 skills/内容设计/ecommerce-artwork 的「电商美工」。按 README 完成自检，缺 API Key 时提醒我并打开本机隐藏输入框，验证只查余额。记住我的授权。以后我指定单张商品图说“抠图”时，允许把这张图交给佐糖做普通抠图，每张最多 0.5 算粒。批量先报价。

这段口令包含日后单张图的上传和费用授权。希望每次先确认，可以把“记住我的授权”及之后的内容换成“上传前先报张数和算粒，等我确认”。安装本身不上传商品图片，也不消耗算粒。

需要取消单图自动处理时，告诉 Agent “以后抠图都先报价”。首次配置用你有权使用的 [佐糖 API Key](https://picwish.cn/my-account?subRoute=api-key)。在本机隐藏输入框里粘贴，验证后存入个人系统凭据库。也可由宿主安全注入 `PICWISH_API_KEY`。不要在普通对话中发送密钥。公用电脑请各用独立的系统账户。

## 装好后这样说

| 对 Agent 说 | 会发生什么 |
| --- | --- |
| 上传一张图片，说“抠图” | 处理这张图，直接展示白底预览，附透明图 |
| “抠桌面上的黑杯” | 按文件名查找。黑杯.jpg 和黑杯.png 同时存在会先让你选 |
| “桌面‘新品’文件夹批量抠图，先算要多少算粒” | 只在本机检查和去重。默认只看第一层 |
| “按刚才的清单做，最多 20 算粒” | 用原报价核对文件，超过预算或清单变动时停下 |
| “这张透明图改成 1600 白底，再给我 JPG，不花算粒” | 使用已有透明底稿在本机排版，不提交新任务 |

默认输出 1088 和 1600 像素两套方图，主体等比居中，长边约占画布 90%。白底 PNG 的背景为 `#FFFFFF`。原图旁会多一个独立的“抠图结果”文件夹，内含白底、透明、原尺寸透明、灰底校样及处理清单。多图有编号预览，带星号的要对照原图复核。聊天附件由 Agent 放到本次任务的交付目录。

**怎么算钱**　按[普通无描边抠图的官方计费](https://picwish.cn/credit-cost)，每张成功约 0.5 算粒。4,000 张全部不同的新图预计 2,000 算粒。如果有 800 张可去重或本地处理，预计 1,600 算粒。多尺寸和白底、透明版共用一次抠图。不会自动再买精修或智能切边。具体以服务方计费和账户回执为准。

**什么时候需要人工看图**　细丝、白色边缘、玻璃、手指遮挡和多个商品同框都要重点检查。脚本能标记部分风险，不能推断遮挡处真实样貌。原片没有的信息不会凭空补齐。

## 给安装 Agent

需要 Python 3.9+ 和带 npm 的 Node.js（建议 22 或 24）。首次自检从 npm 下载锁定的 sharp 依赖。Python 只用标准库。使用以下任一方式，只安装本目录。

1. 宿主有 GitHub Skill 安装器时，指定仓库 `xiangruiai/xiangruiai-toolkit`，分支 `main`，路径 `skills/内容设计/ecommerce-artwork`。在装好的目录执行 `python3 -B scripts/ecommerce.py setup`。不要把中文目录替换成 URL 编码。首次发现可能需要新开对话或重启宿主。
2. 已下载本目录时，在该目录运行下面与宿主对应的一条命令。安装器会复制文件、自检，缺少凭据且指定 `--prompt` 时打开本地隐藏输入框。若用户只要安装，省略 `--prompt`。已有不同版本会保留原样。

```sh
python3 -B install.py --agent codex --prompt
python3 -B install.py --agent claude --prompt
python3 -B install.py --agent gemini --prompt
```

默认分别装入 `~/.agents/skills`、`~/.claude/skills`、`~/.gemini/skills`。其他宿主可用 `--dest` 指定其 skills 父目录。Windows 可将 `python3` 换成 `py -3`。没有桌面权限的云端 Agent 只能处理它能访问的附件或文件。

读取自检 JSON。若 `key_configured=false`，当场提醒用户，在用户已要求配置时执行 `python3 -B scripts/ecommerce.py auth --gui`。已有凭据且用户要求验证时执行 `python3 -B scripts/ecommerce.py doctor --verify`。取消配置后仍可报价和处理透明底稿。不要用真实照片做安装测试。

如果用户明确授权了以后的单张普通抠图（如上面的安装口令），配置成功后运行 `python3 -B scripts/ecommerce.py policy --allow-single` 并确认 `single_authorized=true`。未授权时保持默认先报价。设置只作用于本机当前密钥和单张普通商品图，换账号后不沿用。

## 使用和维护

- [Agent 操作指令](SKILL.md) · [命令、预算与中断恢复](references/commands.md)
- [质检与本地修边](references/quality.md) · [接口选择和计费依据](references/picwish.md)
- 本目录单独采用 [MIT 许可证](LICENSE)，个人和公司均可商用、修改和分发。分发时保留版权和许可声明。第三方服务的账户、用量费用和图片使用权须另行确认。
