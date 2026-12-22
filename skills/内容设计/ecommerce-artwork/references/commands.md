# Agent 操作手册

以下从已安装的技能目录运行。`$PY` 为通过自检的 Python 3.9+，`$ORIG` 是原图文件夹，`$WORK` 为独立、私有、持久的本次工作目录。路径可含空格。命令由 Agent 填写真实路径和用户已确认的预算，不让用户照抄变量。

## 安装与凭据

```sh
python3 -B scripts/ecommerce.py setup --skip-key-check
python3 -B install.py --agent workbuddy
python3 -B scripts/ecommerce.py setup
```

- WorkBuddy 默认 `~/.workbuddy/skills`，可指定 `WORKBUDDY_HOME`。Codex 默认 `~/.agents/skills`，已有 Codex 专属安装时复用其位置。Claude 看 `CLAUDE_CONFIG_DIR` 或 `~/.claude/skills`。Gemini 用 `~/.gemini/skills`。`--dest` 指向 skills 父目录。升级先确认目的地，保留 `previous_version_backup` 和本地扩展。仅安装本技能的公开清单。
- `ready` 表示依赖齐备。`key_configured` 与 `ark_api.configured` 表示能否在本机读取方舟配置。`--skip-key-check` 时为 null。自检绝不为验证密钥而生成图片。
- 缺依赖时复用已有解释器，或在技能目录之外执行 `python3 -m venv "$ENV_DIR"`，再用 `"$ENV_DIR/bin/python" -m pip install -r requirements.txt`。Windows 解释器是 `Scripts\python.exe`。用同一解释器重跑自检、安装和任务。
- `install.py` 默认在支持的本机桌面缺少凭据时弹一次隐藏输入框。只复制文件的宿主在首次安装后运行 `setup --prompt-key`。已经配置就复用，取消后不立即重弹。使用者说“配置 API”时可再运行 `setup --prompt-key`。要更换已有密钥，需用户明确要求后才运行 `auth --gui --replace`。
- 安装时 `--no-prompt` 仅检查，`--skip-key-check` 跳过检查和弹窗。普通 `setup` 不弹窗。`key_prompt` 的 `configured` 表示已保存，`already_configured` 表示沿用，`cancelled` 表示稍后配置，`unavailable` 或 `needs_attention` 时读 `next`。远程、持续集成或无桌面时使用交互终端 `auth` 或宿主秘密变量 `ARK_API_KEY`。不要在聊天或命令参数填写密钥。
- 方舟凭据按 `ARK_API_KEY`、显式 `ECOMMERCE_ARK_KEY_FILE` 或本地 `~/.workbuddy/credentials/ark.json`、`~/.config/ecommerce-artwork/ark.json` 查找。新配置用 `auth --provider ark --gui` 或秘密变量。避免不可信共享机器及会同步的目录。仅受控的宿主秘密管道可用 `--stdin`。
- 图片和回执存本机。默认数据根目录为 macOS 的 `~/Library/Application Support/ecommerce-artwork`、Windows 的 `%LOCALAPPDATA%\ecommerce-artwork`、Linux 的 `$XDG_DATA_HOME/ecommerce-artwork` 或 `~/.local/share/ecommerce-artwork`。可用绝对路径 `ECOMMERCE_ARTWORK_HOME` 指定私有数据根。不要换工作区、移动回执或删除账本来绕过待核。`inspect --work` 只改变预检位置。桌面被重定向时可用绝对路径 `ECOMMERCE_ARTWORK_DESKTOP` 指向真实桌面。

## 自然语言选图

收到“美化”“美美化”“抠图”或当前任务对应的商品原片时，先检查实际附件和可复用结果。明确的商品美化直接按默认标准开始。效果截图仅用于说明，用户只问图片内容时不启动修图。宿主没有接收到只发图的消息时，让用户随图说“美化”。`美化`、`美美化`、`抠图` 和 `beautify` 是 `cutout` 的等价命令，遵守同样的收费确认条件。

```sh
"$PY" -B scripts/ecommerce.py inspect --input "$FILE"
"$PY" -B scripts/ecommerce.py inspect --desktop "铃兰杯"
"$PY" -B scripts/ecommerce.py inspect --desktop-folder "秋冬新品" --recursive
"$PY" -B scripts/ecommerce.py inspect --folder "$ORIG" --recursive --marks
```

每次只选一种输入。`--input` 也可列多张原图。默认读取所选文件夹第一层。用户要整批含子目录时加 `--recursive`。忽略隐藏文件、旧结果目录和目录链接。支持常用单帧 JPG、PNG、WebP，其他格式以本机 Pillow 实际解码为准。图片扩展名和格式须一致。单原件不超过 64 MiB、3,600 万像素。存在错误时先看 `errors` 和 `inventory`，不静默过滤。不同商品或不同配色不合并。

每页 25 张。`--marks` 用本机 macOS Vision 标注疑似文字、条码区域，索引是原图编号，像素框从左上角起算。`--vision` 提示品类和常见外物。都不识别“这一定是品牌”，也不会擦图。无 Swift 或非 Mac 环境直接看联系表和放大原图。不能只看第一张就决定整批都用同一路线。

## 促销贴片、包装和吊牌

先看整体，再看四角、边缘和商品正面。预检的 `--zones` 会额外生成 `zone_sheets`。每行最左是原图，后面是指定区域，按清单编号对应。直接看图确认文字以外的图形。坐标按正向显示的原片分九格。

| 左 | 中 | 右 |
| --- | --- | --- |
| `top-left` | `top` | `top-right` |
| `left` | `center` | `right` |
| `bottom-left` | `bottom` | `bottom-right` |

```sh
"$PY" -B scripts/ecommerce.py inspect --input "$FILE" --zones bottom-left,top-right,center
"$PY" -B scripts/ecommerce.py quote --input "$FILE" --out "$WORK/folded" \
  --subject "一件折叠的格纹衬衫" --issue overlay --issue packaging \
  --zones bottom-left,top-right,center --remove "左下整枚火焰章、右上角促销框、横跨衣身的一次性束带及阴影" \
  --keep "原折叠角度、领型、门襟、纽扣、格线方向和间距"
```

`quote` / `cutout`、`local --candidate` 或精修计划的 `zones` 把指定位置列为必查区域。按图调整，别把示例位置套到每张图。`detail` 逐处登记原图和成品的对应放大框，缺一处都不能完成验收。

- 浮在画面上的火花、无字奖章、图框、价格气泡和宣传图标用 `--issue overlay`。保留商品本身的普通印花和装饰。包装纸带、一次性固定件用 `--issue packaging`，真实背带、腕绳和绳结要留。
- 多层标签用 `--issue tag`。例如 `--zones right,bottom-right --remove "整叠深蓝吊牌、白卡、底卡、专用扣绳和阴影，外侧还原背景，内侧照原褶皱续接绒毛"`。区分外挂卡片和缝进面料的标体。卡片跨过商品轮廓时逐层核对，不留边角。
- 只说“抠图”保持原摆法。用户明确要求“展开做平铺”才在同一张原图的报价和执行参数中加 `--view flat-lay --reference "$SAME_ITEM_FLAT"`。先目检确保第二张是同款同色且真实展开的参考。禁止拿别款、截图缩略图或复制原片代替。参考图一并交给方舟，先报清上传范围及费用，缺参考先停该张。
- 遮挡只涉及可由相邻重复纹理验证的小片区域时，保留轮廓并重点复核。挡住无法确认的领型、结构或配件时标 `--issue occluded`，找到同款同色可靠参考后才附 `--reference` 继续。普通参考图不会触发展开。

## 本地收尾和复用

```sh
"$PY" -B scripts/ecommerce.py local --input "$ALPHA" --out "$WORK/local"
"$PY" -B scripts/ecommerce.py local --input "$FILE" --candidate "$EDITED" --out "$WORK/edited"
"$PY" -B scripts/ecommerce.py remember --input "$FILE" --master "$MASTER" --reviewed
```

`local` 只用已有透明或干净白底、单色近白底。原场景图需先分离商品。`--candidate` 表示已有的独立精修候选，和 `--input` 按相同顺序配对。不能凭目录里有同名图认定已处理。`remember` 只绑定已经对照通过、坐标和像素尺寸与原图一致的透明 PNG，不能覆盖另一版。只在该原片确实需要已复核的旋转角度时加 `--angle`。重复图换名字也能命中，内容变化后重新判断。

## 单图和同类批量

看图后决定本次处理标准。白底或透明原图上有字、品牌标识、吊牌或道具时，分别明确传 `--issue text`、`--issue brand`、`--issue tag`、`--issue external`。可重复。再写清要移除和保留的位置。这样会直接对原片做一次编辑。图标归属不清或实物被遮挡，标 `--issue uncertain-mark` 或 `--issue occluded` 先核对。只有用户明确要保留原字原标才用 `--standard preserve`。

以下为有品牌符号和吊牌的杯子示例。命令中的 `$FILE` 是本次原片，`$CODE` 是刚才预演返回的 `expect`，`$CAP_CNY` 为已确认的人民币上限，不能把密钥放进这些参数。

```sh
"$PY" -B scripts/ecommerce.py quote --input "$FILE" --out "$WORK/cup" --model flash \
  --subject "一只带盖杯" --count 1 --issue brand --issue tag \
  --remove "杯底商标、纸吊牌和专用挂绳、桌面" --keep "盖子、把手、磨砂质感与浮雕花纹"
```

从 `requested`、`unique_images`、`local`、`reused`、`skipped`、`price_breakdown` 与 `estimate.total_cny` 读取范围和金额。`images_to_send` 为预计提交的参考图总次数，`to_generate` 才是新增请求数，重复项已包含在复用项中。报价当下的支出为零。无密钥时只能估价，先处理本机配置再报价。已有待核请求看[查账和恢复](generation.md)。仅当用户同意本次具体范围和报价后执行下一条。

```sh
"$PY" -B scripts/ecommerce.py cutout --input "$FILE" --out "$WORK/cup" --model flash \
  --subject "一只带盖杯" --count 1 --issue brand --issue tag \
  --remove "杯底商标、纸吊牌和专用挂绳、桌面" --keep "盖子、把手、磨砂质感与浮雕花纹" \
  --confirmed --expect "$CODE" --max-cost-cny "$CAP_CNY"
```

- 不加授权参数的 `cutout` 遇到新收费只返回报价并暂停。若无新增请求，可直接用 `cutout` 复用。不自动重试。预演码有效一小时，仅可使用一次。已报过的清单变动后需重新预演，不能将旧同意移到新清单。
- 未指定模型时，报价、执行和精修均默认 Seedream 5.0 Flash。仅用户明确指定 5.5 时，报价和执行同时改成 `--model 5.5`。用户明确要求同条件对照时，用 `--compare` 替代 `--model flash`。返回 `comparison.png` 及 `5.5`、`flash` 两个独立目录，分别复核后择一交付。不得将两个候选混在同一批成品里。
- `--size 1600x1600` 指生成尺寸，`--sizes 1088,1600` 指本地交付尺寸。`--transparent` 要求真实透明度，`--white-only` 只要白底。原始普通照片要透明图时先说明 Flash 限制。用户选定 5.5 后单独报价。`--count 2` 是件数提示。
- 同类整批的报价与执行都换成 `--folder "$ORIG" --recursive --inventory "$INVENTORY"`。`$INVENTORY` 是初始 `inspect` 返回的清单文件。只处理部分时用明确的 `--input` 列表或分组清单。需求各异用[逐图计划](generation.md)。最后按最初整批清单合并。`--workers` 范围 1–4，默认 2。
- `cutout` 已包含排版。部分成功后保留原计划和输出，先查账，再按原参数重新预演。已有成功且校验一致的图可复用。别因换尺寸或重做对照页重新调用收费服务。

## 合并和交付

```sh
"$PY" -B scripts/ecommerce.py combine --folder "$ORIG" --recursive --inventory "$INVENTORY" --from "$WORK/local" "$WORK/cut" "$WORK/refined" --out "$WORK/all"
"$PY" -B scripts/ecommerce.py audit --out "$WORK/all" --marks
```

只列本次实际存在的分组。合并按原路径和内容校验，规格需一致，每个位置一份有效候选。失败件可以用另一组通过的同源候选补齐。默认批量在 `originals` 保留原件，`--no-originals` 可省略。单图用 `--originals` 可另存原片。按[验收说明](quality.md)逐图检查，最后再打包。
