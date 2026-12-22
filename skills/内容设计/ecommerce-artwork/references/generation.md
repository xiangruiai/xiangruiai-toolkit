# 精修计划与中断恢复

## 先看原图，按需要改动的部位下指令

仅用火山方舟 Seedream 5.5 和 Seedream 5.0 Flash。`cutout` 已包含一次编辑和本地收尾。多图先用[分组处理](batches.md)。高级单图或核对旧计划时用本页的 `refine` 和 `finish`。看清商品、数量、形状、颜色、角度、面料、配套件、需去除的外物和位置。手脚或道具遮住实物时，先取同款同色可核实的原片。缺少依据就把该图列为待补，不能要求模型脑补。

| 观察到的细节 | 应怎样写 |
| --- | --- |
| 商标、无字图标、贴纸、独立品牌章、压印 | 逐处列出去掉的品牌标识，续接原材质。保留功能件。 |
| 织标、洗水标、金属标牌 | 米色或同色无字缝标、织标、洗水标、尺码标和金色铭牌整块移除，去净专用底座、针脚、阴影。跨边处补白，内部补齐纹理。 |
| 吊牌、纸卡、标签扣 | 外挂卡全部去掉，包括错叠的多层纸卡、露出的小角、底卡、仅用于挂牌的绳珠和投影。跨轮廓时按原纹理和实物边缘处理。 |
| 角标与包装 | 去掉火焰、星光、整块促销图形及光影、一次性束带。保留真实装饰和功能绑带。原先折叠的仍然折叠。 |
| 杯、瓶、包、首饰、数码 | 指明真实配件、把手、孔隙、五金、反光和非品牌装饰。手握物品时写清移除手及其反射色偏，保留材质光泽，区分真实腕绳和吊牌绳。 |
| 围巾、披肩、带穗纺织品 | 在售主体明确为围巾时逐项列出所见外物，如黑包连金扣、手表、白色外套、座椅或沙发。比对格纹、渐变、折叠和流苏尖端。仅有真实流苏时传 `--fringe "fringe"`，保留原有深色纱线，去掉标签及其专用挂绳。 |
| 多件套、成对商品 | 固定实物数量、相对位置和每件角度。非品牌图案要保留。不同配色各用自己的原图。 |

单张常规美化走 `quick`，不需要逐图计划或九宫格。发现标位需放大，指定逐区检查用 `--zones`，使用[九宫格位置](commands.md)登记必查区域。默认 `--view original` 保持摆法。只有用户明确要求改为平铺才用 `--view flat-lay`，传 `--input 原片 同款展开参考 --bundle`。每行计划可用 `"view":"flat-lay"` 和 `"input":["原片路径","同款同色平铺参考路径"]`。脚本检查参考图存在且不同，款式和颜色由 Agent 对照确认。

默认 `--standard clean` 附加全品类零文字、零品牌、零挂牌规则，连无字品牌标识都去掉。用户明确保留原字原标时才切换 `--standard preserve`。`--label` 可以补充具体标位，`none` 不追加说明。`--prompt` 或 `--prompt-file` 提供自定义画面要求，脚本仍追加成品标准、构图和背景要求。检查各行的实际要求，避免“保留所有图案”与去掉指定商标冲突。不要在任何字段粘贴密钥或无关私人信息。

## 高级单图和已有计划

`$PY` 为通过自检的解释器，`$WORK` 是原图目录外的私有工作区。明确要求处理时用 `--direct`，只上传用户指定的商品和参考原图。给了上限就加 `--max-cost-cny`。只有询价才把 `--direct` 换成 `--dry-run`，在本机估价，不提交。示例变量由 Agent 代填。

```sh
"$PY" -B scripts/ecommerce.py refine --input "$FILE" --out "$WORK/gen/cup.png" \
  --subject "one matte travel mug with its lid" \
  --remove "brand symbol on the front, paper hangtag and tag string, props and background" \
  --keep "original lid, handle, non-brand floral motif, finish, reflections and angle" \
  --meta "$WORK/repair.jsonl" --retries 0 --direct
```

已有的 `--plan` 可用 JSONL、JSON 数组或 CSV，输入和行内 `out` 相对计划文件。新批次必须走 [inspect 和分组验样](batches.md)。高级 `refine --direct` 仅可有一个新增请求，同图明确对比除外。不能用拆单、`--allow-repeat` 或更换提示词绕过验样和防重复计费。已生成的图先 `recover` 或 `review`，逐项退回后按用户明确要求用 `cutout --repair-from` 单独修正。

下面是单张高级计划的一行。`$WORK/plan.jsonl` 的实际路径、内容和标位需按图确认。

```jsonl
{"input":"raw/A/01.jpg","out":"gen/A/01.png","subject":"one woven scarf","zones":"left,bottom-right","remove":"left blank fabric tab and its stitching, lower right gold plaque, price card, sofa and black bag with gold clasp","keep":"plaid alignment, exact folds and colours","fringe":"fringe"}
```

```sh
"$PY" -B scripts/ecommerce.py refine --plan "$WORK/plan.jsonl" --meta "$WORK/repair.jsonl" --skip-existing --retries 0 --direct
```

只问价时改用 `--dry-run`。接受报价后使用 `--confirmed --expect "$CODE" --max-cost-cny "$CAP"`。没有执行码时不得绕开限制。原片、计划、参考、预算、输出和账号须与报价时一致。无新增费用时按原计划核验并复用，不覆盖原图。

## 参数和价格

- 默认火山方舟 Seedream 5.0 Flash，生成底稿用 `1600x1600`、PNG、`opaque`、`b64_json`，不加可见水印。本地排版默认交付一份 1088×1088 JPG，不为转换文件格式或边长再次调用模型。每张输出约 ¥0.12，参考图输入免费。单张输出最多 10 张同一商品的参考图。勿把不同款式放进同一请求。单图多角度用 `--input 原图 参考图 --bundle --out 候选.png`，或计划行的 `input` 数组。第一个文件是要交付的原片。
- 仅明确指定时用 `--model 5.5`。一张参考图和一张 1600 方图预计 ¥0.18，2048 方图约 ¥0.28。每增加一张参考图增加 ¥0.05。计划行可显式指定 `model`。核对 4.0 旧计划时按实际回执补回原模型，切勿仅因默认值变化重复提交。
- 用户明确要比较时，同一原片建两行，分别填 `"model":"5.5"` 与 `"model":"flash"`，其他条件相同。两款各出一张 1600 方图约 ¥0.30。只在用户明确要求对比时使用 `cutout --direct --compare`。只问价用 `quote --compare`。
- 透明输出使用 `--background transparent --output-format png`。要透明素材就核验真实通道和局部残片，不给模型同时要求白色背景。只做白底用默认不透明。Flash 透明模式只接受一张实际含透明像素的参考图。普通照片要透明时先说明限制，用户明确选择后才改用 5.5。`--flatten-white` 只生成辅助图，仍要收尾核验。
- `ark models` 查看当前脚本支持的价表，`ark estimate --size 1600x1600 --inputs 1 --batches 10` 仅作粗算。计费依据以[官方模型定价](https://docs.volcengine.com/docs/ark/model-pricing?lang=zh)和[图片生成接口](https://docs.volcengine.com/docs/ark/image-generation-api?lang=zh)为准，2026-12-22 复核。未知型号、超档分辨率和未定价配置会阻止整批提交。禁止暗中切换服务或模型。

## 收尾与恢复

1. 用 `finish` 只读核对私有账本、所有输入和输出。`--` 后重复同一生成选择参数，去掉 `--direct`、执行确认、预算及覆盖开关。`--` 前为本次排版规格，精修候选目录与最终结果必须分开。

```sh
"$PY" -B scripts/ecommerce.py finish --out "$WORK/refined" -- \
  --plan "$WORK/plan.jsonl" --meta "$WORK/repair.jsonl" --skip-existing --retries 0
```

2. 同一原片的两款对照，在 `finish` 的 `--` 前加 `--compare`，或用 `--select-model 5.5` / `--select-model flash` 只导出选定版本。不再收费。原片、候选和日志都保留。缺图、截断文件、内容不符、无可信成功回执或显式跳过的行不能靠同名文件补齐。若旧版只留下外部日志，先逐张核对，已有候选走 `local --candidate`，不为重建回执再次付费。
3. 默认不重试。用户明确允许且服务明确拒绝并返回已识别的限流错误时，方可预先指定 `--retries`。提交超时、5xx、回执冲突、输出损坏等都可能已扣费。先执行 `ark pending`，沿请求编号查方舟账单，核实后用 `ark reconcile --id "$ID" --outcome billed --evidence "$REF"` 或 `not-billed` 记录结论。`$REF` 只用非敏感回执编号。对账本身不生成图片。缺少账单证据就保留待核状态。不要把估算写成实际扣款。
4. 只在用户要求继续时处理未完成部分。已成功且校验一致的结果用 `--skip-existing`。宿主为预览建立了硬链接时，仍可核对私有回执后只读复用。不得覆盖或直接改动原图或回执。按[全品类验收](quality.md)存放大对照再交付。
