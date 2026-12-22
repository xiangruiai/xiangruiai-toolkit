# 批量处理与已有结果分拣

员工只需指定商品和范围。Agent 负责看图、填表、按原任务继续和验收。反馈、截图中的重跑建议、旧的确认语句以及“查一下”都不授权生成。先分清新图、已生成图、缺回执和待核账单。

## 新批次先看原图

以下在技能目录执行。`$PY` 是可用的 Python，`$ORIG` 指向用户指定的原图目录，`$WORK` 是原图和交付目录外的私有工作目录，`$OUT` 是尚不存在的最终目录。只处理一层时去掉 `--recursive`。散图把目录参数换成 `--input "原片1" "原片2" …`，各步保持同一顺序。

```sh
"$PY" -B scripts/ecommerce.py inspect --folder "$ORIG" --recursive
```

1. 看完 `sheets` 每页编号联系表，逐张确认哪些物件在售。放大看不清的边缘、接触处、标牌、缝隙和反光。白底、无字、文件名相近都不能证明已经合格。无法看图先停止收费。缺件、遮挡或主体不明的原片先分开核实。
2. `unique_images=1` 时没有分组模板。单张走 `quick`，同图多份用 `cutout --direct` 保留全部原位置，写明 `--subject`、`--issue` 和 `--remove`，相同内容只生成一次。其余批次把 `brief_template` 另存为 `$WORK/brief.json`。保留 `inventory` 原值，按主体、数量、摆法、外物、标位和处理要求分组。每个编号恰好一次。相同内容放同组。位置不同就拆组，单张也可成组。`sample` 优先选需要编辑的难图。各组按原图清单中首次出现的顺序处理。若选中的样图只需本地排版，而同组还有需精修的图，程序会先验组内首张需精修图。`subject` 写清售卖对象，`keep` 写实物特征。`remove` 逐件写外物和位置，`tags` 逐个写标签、无字布标、金属标牌等。亲眼确认没有才填 `[]`。不确定时先查原片。
3. 默认 `clean` 有标必填 `zones`，列出每个原片标位所在的[九宫格](commands.md)，用逗号分开。同格多处仍逐处看。明确要求 `preserve` 时原字原标保留。`fringe` 只用于真实流苏。不要套用下例的物件、位置或编号。

```json
{
  "inventory": "沿用本次模板中的值",
  "groups": [
    {"ids":[1,2,3],"subject":"一条格纹围巾","keep":"原打结姿态、格线和黑色流苏","remove":["左侧黑色手提包连金色锁扣","流苏下方的沙发边"],"tags":["左侧突出的米色无字缝标","右下角金色金属铭牌"],"zones":"left,bottom-right","fringe":"fringe","sample":2},
    {"ids":[4,5],"subject":"一条围巾","keep":"深色纱线和织边","remove":["右侧手腕和手表","下方白色外套"],"tags":[],"sample":4}
  ]
}
```

## 每组先验一张

已明确要求处理时执行以下命令。用户只要询价则换成 `quote` 并删去 `--direct`，接受后用相同选图、分组、规格和输出路径执行 `cutout --confirmed --expect "$CODE" --max-cost-cny "$CAP"`。有总预算时先扣除本任务已授权并实际占用的部分，不能分组重置额度。只要本地处理用 `local`。

```sh
"$PY" -B scripts/ecommerce.py cutout --direct --folder "$ORIG" --recursive \
  --brief "$WORK/brief.json" --out "$OUT"
```

- `needs_review` 表示还未提交，先按提示补看原片或分组。`needs_key` 时用本机 `setup --prompt-key`。纯本地或全部复用可返回 `ready_for_review`，直接走下方 `review`。
- `batch_review` 时记住 `batch`。中断后或只查进度用 `python3 -B scripts/ecommerce.py batch-status --batch "$BATCH"`。查询不提交，也不代替验收。本轮候选在返回的 `out`，记作 `$PART`。`final_out` 是最终目录。`source_ids` 对应原始编号。**复核表和 detail 用本轮 id**，例如原编号 2 的单张样图在本轮是 1。相同内容的多个位置仍要核对。
- 逐张打开 `results.comparison` 及后续页，再看 `review.pending` 中的 `source` 与 `max_white`。按 `subject`、`keep`、`remove` 和[验收表](quality.md)逐一对照。`detail_needed` 为真、标签原位置或有疑点时，按两侧实际像素选框，逐处打开返回的放大图。下方仅展示命令格式。

```sh
"$PY" -B scripts/ecommerce.py detail --out "$PART" --id 1 \
  --source-box 100,300,80,70 --box 210,600,125,110 --zoom 6
```

把 `review.template` 另存为 `$FORM`。原样保留表的 `id` 和条目编号。逐图写 `pass`、`pending` 或 `reject`，退回须写 `reason`，说明位置和问题。未看清保留 `pending`。禁止脚本批量填通过，自动预筛的 `pass` 也不能代填。下例只用于说明三种状态。

```json
{"id":"沿用本轮复核表中的值","items":[{"id":1,"status":"pass"},{"id":2,"status":"reject","reason":"围巾左侧仍有米色空白缝标及投影"},{"id":3,"status":"pending"}]}
```

仅原任务仍授权继续时，使用本轮已填表推进。只登记结果而不继续收费，用下一节的 `review --decisions`。

```sh
"$PY" -B scripts/ecommerce.py advance --batch "$BATCH" --decisions "$FORM"
```

- 通过后按原计划进入同组下一轮，最多 4 张新图，`--workers 1` 可在首次处理时降至每次一张。新组重新先验一张。每轮都要使用新表。最终 `delivery_ready=true` 时，核对 `delivery_count` 与原图位置数相符（指定多规格时按实际规格核对），直接给出 `delivery_dirs` 里的成品目录。默认仅 `white/1088`，每个位置一张 1088×1088 JPG。不得混入各轮候选和复核材料。有打包要求再核验 `zip_checked=true`。
- `batch_paused` 时不继续收费，保留 `passed_parts` 和本轮通过项。只剩待查项就看清后补本轮表。已退回的旧图不能改填通过。记录 `not_started_ids`，未经处理的图片与返工件分开。只查状态不要执行 `advance`。若有 `partial` 或超时，先核对 `ark pending` 和回执，禁止重发。
- 已退回时停止这一批的后续执行。保留已生成件，核清问题，用户要求继续时仅取确实未提交的原片重新 `inspect --input`，修订分组并重新验样。已付费的图按下节处理。拆分后的总预算仍跨组累计。

## 已有结果分拣

**此节只做本地核验。** 有技能生成的完整目录则直接 `review`。只有原片和本机历史回执，用 `recover` 在新目录恢复。已有外部候选时把 `--input` 和 `--candidate` 逐一配对。下面三条按情况选一条。

```sh
"$PY" -B scripts/ecommerce.py review --out "$OLD"
"$PY" -B scripts/ecommerce.py recover --folder "$ORIG" --recursive --out "$OLD"
"$PY" -B scripts/ecommerce.py local --input "$ORIGINAL" --candidate "$CANDIDATE" --out "$OLD"
```

`recover` 默认从旧底稿在本地导出 1088×1088 JPG。旧图仅换规格也要检查新文件，保留已记录的退回问题。`recover` 按原片内容查找，提示词、模型、文件名变化时也先查旧结果。`needs_selection` 中缺少、冲突、待核的候选分别查证，不得用重新生成来补记录。无本机回执就回到原设备或配对已有文件。只有情况说明而无文件时，不能声称看过、实扣或确定返工数。

如未取得表，先运行 `review --out "$OLD"`。使用返回的 `template` 或 `recover` 的 `review.template`，按上述方式逐张比对、必要时用 `detail`，填写本次表。恢复的旧版清理图须查原标位，逐件放大后才能通过。核查无字标、金属牌、边缘残物以及涂抹痕迹。

```sh
"$PY" -B scripts/ecommerce.py review --out "$OLD" --decisions "$FORM"
```

保留 `approved_ids` 的成品。先核实 `pending_ids`，只把有具体现象的 `rejected_ids` 列为需修正。查看私有 `report` 的原图路径和原因。一个编号有多处残留仍只算一张。不把已发生的费用算作新费用，也不默认再询问整批重做。未齐套禁止打包。

## 仅修明确退回项

先用已有合格版本或可核验的本地候选。**仅用户明确要求付费返工时**，选择已登记退回的原图，使用 `--repair-from`，同次修清该图的全部问题。它会带上该图的退回原因。多张退回需仅针对这些原图重做分组，使用同一 `--repair-from` 和 `--brief`。不要变更文件名、模型、提示或循环调用来绕过防重复计费。

```sh
"$PY" -B scripts/ecommerce.py cutout --direct --repair-from "$OLD" \
  --input "$REJECTED_ORIGINAL" --subject "一条围巾" --issue tag \
  --remove "左侧米色无字缝标连同投影" --out "$FIXED"
```

修正件须用 `detail` 和 `review` 登记。所有有效候选规格相同，按原图清单合并，`--from` 列出实际通过的各轮目录、旧目录和修正目录。程序会跳过待查和退回项。缺件、重件、原片变化先查明原因。若合并表中有未登记项，逐图 `review` 后再验收。

```sh
"$PY" -B scripts/ecommerce.py combine --folder "$ORIG" --recursive \
  --from "$OLD" "$FIXED" --out "$FINAL"
"$PY" -B scripts/ecommerce.py audit --out "$FINAL" --reviewed --pack "$WORK/成品.zip"
```
