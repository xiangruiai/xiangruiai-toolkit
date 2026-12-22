# Agent 操作手册

以下从已安装的技能目录运行。`$PY` 为通过自检的 Python 3.9+，`$ORIG` 是原图文件夹，`$WORK` 为独立、私有、持久的本次工作目录。路径可含空格。命令由 Agent 填写真实路径和用户给出的预算（如有），不让用户照抄变量。

## 常规单张附件

发来普通商品原片说“美化”时用 `quick`。看清的单张照片直接从第一条命令开始。以一双鞋为例，`--pair` 说明有两件，`--issue external` 处理手脚和无关道具。没有这些情况就省略相应参数。

```sh
"$PY" -B scripts/ecommerce.py quick --direct --input "$FILE" --out "$WORK/shoes" --pair \
  --subject "一双毛绒拖鞋" --issue external --remove "左侧手指、右下露出的脚和地毯"
```

打开 `comparison`，左侧原片按 EXIF 方向显示，最长边超过 1088 才缩小。右侧按原尺寸展示解码后的 1088×1088 JPG，便于检查实际交付效果。确认数量、材质、配色、摆法和清理位置。正常情况只需看这一页。若有无法判断的遮挡、漏标或缺件，按[验收说明](quality.md)查具体位置。通过目检后再执行下方命令。

```sh
"$PY" -B scripts/ecommerce.py audit --out "$WORK/shoes" --reviewed
```

`delivery_ready=true` 时直接展示或附上 `files` 中唯一的 JPG。Agent 自行完成目检和验收，不让员工手动选图或转格式。若失败只处理报告中的问题，不重新生图。此入口限一张明确原片、默认白底和默认模型，不接收多图、展开、对比、手动区域、额外模型或报价参数。要先询价时从一开始就用 `quote`。限定总预算用 `--max-cost-cny`。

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

收到“美化”“美美化”“抠图”或当前任务对应的商品原片时，先检查实际附件和可复用结果。明确的商品美化直接按默认标准开始。效果截图仅用于说明，用户只问图片内容时不启动修图。宿主没有接收到只发图的消息时，让用户随图说“美化”。`美化`、`美美化`、`抠图` 和 `beautify` 等同于 `cutout`。附件单图用上面的 `quick --direct`。其他明确的在线处理带 `--direct`。用户明确只想问价时才改用 `quote`，不上传。

已经看清的单张附件直接使用下方单图命令。需要定位文件、检查目录或放大局部时才单独预检。

```sh
"$PY" -B scripts/ecommerce.py inspect --input "$FILE"
"$PY" -B scripts/ecommerce.py inspect --desktop "铃兰杯"
"$PY" -B scripts/ecommerce.py inspect --desktop-folder "秋冬新品" --recursive
"$PY" -B scripts/ecommerce.py inspect --folder "$ORIG" --recursive --marks
```

每次只选一种输入。`--input` 也可列多张原图。默认读取所选文件夹第一层。用户要整批含子目录时加 `--recursive`。忽略隐藏文件、旧结果目录和目录链接。支持常用单帧 JPG、PNG、WebP，其他格式以本机 Pillow 实际解码为准。图片扩展名和格式须一致。单原件不超过 64 MiB、3,600 万像素。存在错误时先看 `errors` 和 `inventory`，不静默过滤。不同商品或不同配色不合并。

每页 25 张。`--marks` 用本机 macOS Vision 标注疑似文字、条码区域，索引是原图编号，像素框从左上角起算。`--vision` 提示品类和常见外物。都不识别“这一定是品牌”，也不会擦图。无 Swift 或非 Mac 环境直接看联系表和放大原图。不能只看第一张就决定整批都用同一路线。

## 用户明确要求逐区检查时

去角标、包装与吊牌本身无需逐格复核。用 `--issue` 描述问题即可。需要指定区域时，预检的 `--zones` 会额外生成 `zone_sheets`。每行最左是原图，后面是指定区域，按清单编号对应。直接看图确认文字以外的图形。坐标按正向显示的原片分九格。

| 左 | 中 | 右 |
| --- | --- | --- |
| `top-left` | `top` | `top-right` |
| `left` | `center` | `right` |
| `bottom-left` | `bottom` | `bottom-right` |

```sh
"$PY" -B scripts/ecommerce.py inspect --input "$FILE" --zones bottom-left,top-right,center
"$PY" -B scripts/ecommerce.py cutout --direct --input "$FILE" --out "$WORK/folded" \
  --subject "一件折叠的格纹衬衫" --issue overlay --issue packaging \
  --zones bottom-left,top-right,center --remove "左下整枚火焰章、右上角促销框、横跨衣身的一次性束带及阴影" \
  --keep "原折叠角度、领型、门襟、纽扣、格线方向和间距"
```

`quote` / `cutout`、`local --candidate` 或精修计划的 `zones` 把指定位置列为必查区域。按图调整，别把示例位置套到每张图。`detail` 逐处登记原图和成品的对应放大框，缺一处都不能完成验收。

- 浮在画面上的火花、无字奖章、图框、价格气泡和宣传图标用 `--issue overlay`。保留商品本身的普通印花和装饰。包装纸带、一次性固定件用 `--issue packaging`，真实背带、腕绳和绳结要留。
- 有布标、铭牌、叠挂卡片时用 `--issue tag`。例如 `--remove "左侧米色缝标、整叠深蓝吊牌、白卡、底卡、专用扣绳和阴影，外侧还原背景，内侧照原褶皱续接绒毛"`。无字标体也整块去掉，不能只擦字。保留功能扣与承重连接处。
- 只说“抠图”保持原摆法。用户明确要求“展开做平铺”才在同一张原图的报价和执行参数中加 `--view flat-lay --reference "$SAME_ITEM_FLAT"`。先目检确保第二张是同款同色且真实展开的参考。禁止拿别款、截图缩略图或复制原片代替。仅将用户指定的原片与同款参考图交给方舟，缺参考先停该张。
- 遮挡只涉及可由相邻重复纹理验证的小片区域时，保留轮廓并重点复核。挡住无法确认的领型、结构或配件时标 `--issue occluded`，找到同款同色可靠参考后才附 `--reference` 继续。普通参考图不会触发展开。

## 本地收尾和复用

```sh
"$PY" -B scripts/ecommerce.py local --input "$ALPHA" --out "$WORK/local"
"$PY" -B scripts/ecommerce.py local --input "$FILE" --candidate "$EDITED" --out "$WORK/edited"
"$PY" -B scripts/ecommerce.py remember --input "$FILE" --master "$MASTER" --reviewed
```

`local` 只用已有透明或干净白底、单色近白底。原场景图需先分离商品。`--candidate` 表示已有的独立精修候选，和 `--input` 按相同顺序配对。不能凭目录里有同名图认定已处理。`remember` 只绑定已经对照通过、坐标和像素尺寸与原图一致的透明 PNG，不能覆盖另一版。只在该原片确实需要已复核的旋转角度时加 `--angle`。重复图换名字也能命中，内容变化后重新判断。

## 有额外规格的单图

看图后决定本次处理标准。白底或透明原图上有字、品牌标识、吊牌或道具时，分别明确传 `--issue text`、`--issue brand`、`--issue tag`、`--issue external`。可重复。再写清要移除和保留的位置。这样会直接对原片做一次编辑。图标归属不清或实物被遮挡，标 `--issue uncertain-mark` 或 `--issue occluded` 先核对。只有用户明确要保留原字原标才用 `--standard preserve`。

图已在当前对话中看清时，不要重复检查环境或先报价。处理后目检，有标签时再做原标位放大对照。

```sh
"$PY" -B scripts/ecommerce.py 美化 --direct --input "$FILE" --out "$WORK/cup" \
  --subject "一只带盖杯" --count 1 --issue brand --issue tag \
  --remove "杯底商标、纸吊牌和专用挂绳、桌面" --keep "盖子、把手、磨砂质感与浮雕花纹"
```

这一节的 `cutout` 要打开 `results.comparison`、`results.first.max_white`。单图 `quick` 看无损 `comparison`。示例中有吊牌，需按[验收说明](quality.md)用 `detail` 看清原标位。若指定了 `--zones`，逐区放大核对。实看通过再运行。

```sh
"$PY" -B scripts/ecommerce.py audit --out "$WORK/cup" --reviewed
```

- `--direct` 只用于明确的处理指令。内部计算去重后的实际新增数、金额和可用回执，按本次计划执行，不自动重试。可传 `--max-cost-cny` 限制总额。若用户限制总预算，整个任务累计使用同一个额度。只允许免费时用 `local`。授权范围不清只问缺少的信息。若收到 `needs_key`，走本机隐藏输入框。
- **明确要报价**时，把 `美化 --direct` 改为 `quote`，移除执行参数。看 `requested`、`unique_images`、`local`、`reused`、`skipped`、`price_breakdown` 和 `estimate.total_cny`。`to_generate` 是去重后的新增请求数，`images_to_send` 含参考图。只问价不提交。接受本次报价再换 `cutout --confirmed --expect "$CODE" --max-cost-cny "$CAP_CNY"`，其余参数不变。预演码一小时有效，只能用一次。参数或原片变化后不得沿用旧确认。纯复用无需确认码。
- 为兼容旧脚本，裸 `cutout` 无执行参数时仍不产生新费用。不要把这个兼容入口当成日常工作流。用户已经要求先询价时，不用 `--direct` 代替报价确认。后台成本字段留作核账，平时直接交图。
- 未指定模型默认 Flash。明确指定才用 `--model 5.5`。明确要求同条件对比才用 `--compare`，同图同提示词两款各一次。返回 `comparison.png` 和两套独立目录，只交选中版本。
- 默认生成底稿 `--size 1600x1600`，本地交付 `--sizes 1088 --format jpg`，每个原图位置一张 1088×1088 JPG。要 1088 成品只改 `--sizes`，勿改在线生成尺寸。`--format png` 只出 PNG，`--format both` 两种都出，`--jpg` 等同 `--format jpg`。多规格可指定 `--sizes 1088,1600`。换规格优先 `recover` 复用旧底稿，重新检查实际导出图。`--transparent` 要求真实透明 PNG 并附白底，`--white-only` 只要白底。普通原片生成透明图需明确选择 5.5。`quick`、`quote` 和 `cutout` 都支持 `--pair`，等同于 `--count 2`。成套两件同框只生成一张。
- 多图及目录改走[分组验样和分拣](batches.md)。先 `inspect` 逐项看图，后续沿用相同范围和顺序。`cutout --brief` 先出每组代表样，复核通过才用 `advance` 处理下一轮。`--workers` 可取 1–4，默认 4。只有旧图或反馈先用 `review` 或 `recover`，禁止重复下单。
- `cutout` 已包含收尾。若仅需换尺寸或完善排版，先用原稿或私有回执，不能因预筛提示重新生成。`timing_s.total` 是进程内处理时长，`generation` 是请求执行（含读写及复用）耗时，`export` 为本地收尾时长，单位秒。宿主思考、启动和查看文件的时间另计。

## 合并和交付

只合并白底格式与规格一致的批次。旧版 PNG 和新版 JPG 需先按同一规格从底稿本地导出。通过验收后，`delivery_count` 是成品文件数，`delivery_dirs` 给出成品目录。只交付这些目录中的图片或已核验的压缩包。

```sh
"$PY" -B scripts/ecommerce.py combine --folder "$ORIG" --recursive --inventory "$INVENTORY" --from "$WORK/local" "$WORK/cut" "$WORK/refined" --out "$WORK/all"
"$PY" -B scripts/ecommerce.py audit --out "$WORK/all" --marks
```

只列本次实际存在的分组。按原路径和内容校验，各组规格一致，先保留通过项。待查或已退回的候选不参与合并。只有原始清单每个位置恰好一份有效候选才齐套。批量在 `originals` 保留原件，`--no-originals` 可省略。单图用 `--originals` 可另存原片。按[验收说明](quality.md)逐图登记，最后再打包。
