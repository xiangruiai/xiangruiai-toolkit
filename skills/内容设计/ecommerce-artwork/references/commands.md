# 电商美工操作手册

从本技能目录运行，输入和输出优先用绝对路径。所有路径按参数传递，文件名中的引号和符号不得拼成可执行代码。本技能不做本地抠图、不用佐糖；改图只走整图生成式重绘——首选火山方舟 Seedream 5.5 API（`arkgen.py`，按张计费、先报价）或平台内置图像编辑工具，生成后的对齐/纯白归一/导出/指标由 `finalize.py` 在本地 0 费用完成。

量产批量按同一条链路走：`arkgen.py generate --plan`（逐图提示词的 JSONL/CSV 计划，支持断点续跑、预算上限、meta 复用）→ `finalize.py --input-dir`（批量收尾、输出 `auto_verdict` 预判与 `--report` 留痕）。

> 所有命令在缺省环境可能没有 Pillow/NumPy/SciPy；本地收尾类脚本请用已装依赖的解释器（如 `PYTHONPATH=<site-packages> python3 -S -B …`），`arkgen.py` 只用标准库。

## 首次配置与自检

```sh
python3 -B scripts/ecommerce.py setup
python3 -B scripts/ecommerce.py version
python3 -B scripts/arkgen.py models
```

- `setup` 返回 `skill_version`、`dependencies`（Pillow / NumPy / SciPy 是否就绪及安装命令）、`ark_api`（`configured`、`key_source`、`default_model=doubao-seedream-5-5-261028`、`default_size=1600x1600`，**不含 Key 明文**）、`local_cutout=false`、`zuotang_api=false`。不联网、不上传图片。
- 缺依赖时先征得用户同意再运行 `python3 -m pip install Pillow NumPy SciPy`，再复检。
- Ark Key 配置（三选一，由用户在本机完成）：环境变量 `ARK_API_KEY`；文件 `~/.workbuddy/credentials/ark.json`（`{"api_key":"..."}`，`chmod 600`）；或 `ECOMMERCE_ARK_KEY_FILE` 指向的凭据文件。`arkgen.py` 与 `setup` 都**不会打印 Key**。
- 运行目录默认是用户数据目录下的 `ecommerce-artwork`，macOS 在 `~/Library/Application Support`，Windows 在 `%LOCALAPPDATA%`，Linux 在 `$XDG_DATA_HOME` 或 `~/.local/share`。设置 `ECOMMERCE_ARTWORK_HOME` 可指定独立绝对路径。不要把运行目录或私有工作区放进交付目录、公开仓库或共享盘。

## 先识别、去重（0 费用）

```sh
python3 -B scripts/recognize.py --folder "/path/to/products" --recursive --work "$WORK"
python3 -B scripts/recognize.py --input "/path/to/a.jpg" "/path/to/b.jpg" --work "$WORK"
python3 -B scripts/recognize.py --folder "/path/to/products" --recursive --work "$WORK" --vision
```

- 本地生成 25 张一页的联系表 `sheets.directory/sheet-*.jpg` 与 `sheets.index`（编号到原路径映射），只写私有 `$WORK`，不改原图、不上传。
- `--vision` 为可选项：调用本机 macOS Vision 给出品类/眼镜/人物等线索，逐张运行较慢，不可用时直接看联系表；标签只是提示，不能据此自动删件或判定主体数量。
- `--full` 才输出逐图标签，仅用于小批疑点；整批用默认摘要控制 token。
- 去重示例（只读，不改文件）：
  ```sh
  cd "/path/to/products" && find . -type f \( -name '*.jpg' -o -name '*.jpeg' -o -name '*.png' -o -name '*.webp' \) -print0 | xargs -0 md5 -r > "$WORK/md5.txt"
  ```
  同一 MD5 只需生成一次，其余位置复用结果。

## 下单前报价（0 费用、不联网）

```sh
python3 -B scripts/arkgen.py estimate --size 1600x1600 --batches 100
python3 -B scripts/arkgen.py models
```

- `estimate` 输出：`output_pixels`、`output_tier`、`output_unit_cny`、`inputs_cny`、`outputs_cny`、`total_cny`、`per_batch.total_cny`，以及 `quote_rule`。
- 内置价表（2026-12-22 官方基础价，元）：Seedream 5.5 输入 0.05/张（含首张）；输出 ≤261 万像素 0.13、≤463 万 0.23、≤830 万 0.52；**1600×1600 单图编辑 0.18 元/张，2K 0.28 元/张**。5.0 pro 首张输入免费 / 其余 0.02、输出 0.30 / 0.60；5.0 flash 输入免费、输出 0.12；4.0 0.20。实际以方舟账单为准。
- 先报“唯一图张数 × 单价 = 合计人民币”，用户确认后再 `generate`。
- 批量不改用逐张命令：把唯一图写成 `--plan` 计划文件后先 `--dry-run`（0 费用逐行校验并汇总估价），再带 `--max-cost-cny <已确认金额>` 执行。`--max-cost-cny` 默认 50 元，预估超过会在发任何请求前报错；0 表示不限。

## 生成式重绘（Seedream 5.5，唯一改图 CLI）

```sh
# 1) 先 dry-run 看模板提示词与估价（不发请求、不扣费）
python3 -B scripts/arkgen.py generate \
  --input "/path/to/orig.jpg" --out "$WORK/gen/D019.png" \
  --subject "plaid wool scarf" \
  --remove "brown-lens sunglasses; printed fashion photo card; hanging paper tag with string and round white bead; black handbag; gray woven sofa; wooden floor" \
  --keep "same plaid pattern, same gradient from dark gray to light gray, same folds, same rolled top edge, same size and position in the frame" \
  --fringe "fringe" \
  --extra "Remove the gray mesh-like haze over the fringe and render clean individual strands with soft tapered tips." \
  --dry-run

# 2) 去掉 --dry-run 真跑（到这一步才联网、才计费）
python3 -B scripts/arkgen.py generate \
  --input "/path/to/orig.jpg" --out "$WORK/gen/D019.png" \
  --subject "plaid wool scarf" --remove "…; …" --keep "…" --fringe "fringe" \
  --extra "…" --meta "$WORK/gen/meta.jsonl"

# 3) 小批量快捷：共用同一套提示词，每输入一次请求，输出 <stem>_gen.png（默认 4 并发）
python3 -B scripts/arkgen.py generate --input a.jpg b.jpg --out-dir "$WORK/gen" \
  --subject "…" --remove "…" --fringe "…" --meta "$WORK/gen/meta.jsonl"

# 3b) 量产批量：--plan 计划文件（每张唯一图一行、各自提示词；JSONL 或 CSV）
# 字段：input（必填，路径或数组）、subject 或 prompt（二选一，或 prompt_file）、
#       remove/keep/label/fringe/extra、out、model、size、background、skip
echo '{"input": "orig/D019.jpg", "subject": "plaid wool scarf", "remove": "sunglasses; hanging paper tag with string and round white bead; wooden floor", "keep": "same plaid pattern, folds, rolled top edge, colors", "fringe": "fringe", "extra": "Remove the gray mesh-like haze over the fringe.", "out": "gen/D019.png"}' > "$WORK/plan.jsonl"
echo '{"input": "orig/D013.jpg", "subject": "navy knit beanie", "remove": "paper price tag with string; wood table", "fringe": "none", "out": "gen/D013.png"}' >> "$WORK/plan.jsonl"
# 先 dry-run 逐行校验 + 汇总估价（0 费用；大计划只回 sample，加 --verbose 才展开全部）
python3 -B scripts/arkgen.py generate --plan "$WORK/plan.jsonl" --out-dir "$WORK/gen" \
  --meta "$WORK/gen/meta.jsonl" --dry-run
# 用户确认后真跑：--skip-existing 断点续跑；--max-cost-cny 覆盖用户已确认预算
python3 -B scripts/arkgen.py generate --plan "$WORK/plan.jsonl" --out-dir "$WORK/gen" \
  --meta "$WORK/gen/meta.jsonl" --skip-existing --max-cost-cny 180
# CSV 也可：表头 input,subject,remove,keep,fringe,extra,out（字段为空则用模板默认/CLI 默认）

# 4) 多参考图融合/多角度：一次请求带多张图，最多 10 张
python3 -B scripts/arkgen.py generate --input front.jpg back.jpg --bundle \
  --out "$WORK/gen/fused.png" --prompt-file "$WORK/prompt.txt"

# 5) 透明底素材（非白底交付用；需逐块检查孤立残片）
python3 -B scripts/arkgen.py generate --input orig.jpg --out "$WORK/gen/cut.png" \
  --subject "…" --remove "…" --background transparent --output-format png --flatten-white
```

| 参数 | 含义 |
| --- | --- |
| `--input/-i` | 一张或多张原图。默认每张独立一次请求；加 `--bundle` 时作为同一次请求的多张参考图。与 `--plan` 二选一 |
| `--plan` | 批量计划文件（JSONL / JSON 数组 / CSV）：每行一张唯一图，字段 `input`（必填）、`subject` 或 `prompt`/`prompt_file`、`remove/keep/label/fringe/extra`、`out`、`model/size/background`、`skip`；相对路径相对计划文件目录。全部行在花钱前校验，任何一行有错整批不发出 |
| `--out` / `--out-dir` | 输出文件 / 输出目录（批量必填 `--out-dir`；`--plan` 行未写 `out` 时输出到 `--out-dir/<stem>_gen.png`；已存在同名输出先报错，需 `--overwrite` 或 `--skip-existing`） |
| `--prompt` / `--prompt-file` | 完整提示词（与模板参数二选一优先）；不传时用 `--subject` 触发内置模板 |
| `--subject` | 商品名（英文更稳）；内置模板必填 |
| `--remove` | 要移除的外物清单，分号分隔；漏列会残留 |
| `--keep` | 锁定商品特征（默认 `same material, same pattern, same colours, same proportions`），模板会自动加“不移动/旋转/缩放/裁切/镜像/重排、保持构图” |
| `--label` | 标签句；默认自动“缝制标留白、整图零文字”；`none` 去掉该句（无标签商品）；也可传自定义句（支持 `{subject}` 占位） |
| `--fringe` | 边缘/流苏词（默认 `fringe, edges`）；`none` 去掉“silhouette/corners/edges”句 |
| `--extra` | 追加一句话（如灰影句、特定材质要求） |
| `--model` | 默认 `doubao-seedream-5-5-261028`；其它见 `models` |
| `--size` | 默认 `1600x1600`（2.56M 像素，落 0.13 元档）；可 `1K/1.5K/2K` 或 `WxH`；仅需 2048 大图时用 `2K`（+0.10 元） |
| `--background` | `opaque`（默认，白底交付用）/ `transparent`（透明素材；须 `--output-format png`）/ `auto` |
| `--output-format` | `png`（默认）/ `jpeg` |
| `--response-format` | `b64_json`（默认，直接落盘）/ `url` |
| `--bundle` | 把全部 `--input` 作为同一次请求的多参考图 |
| `--concurrency` | 批量并发（默认 4；官方限流 50 IPM） |
| `--timeout` / `--retries` | 单次超时秒数（默认 300）/ 429、5xx、网络错误重试次数（默认 1；4xx 不重试） |
| `--flatten-white` | 透明底输出时另存 `<stem>_white.png`（合成纯白底，需要 Pillow） |
| `--skip-existing` | 输出已存在的条目跳过且不发请求（断点续跑）；与 `--overwrite` 互斥 |
| `--max-cost-cny` | 本次预估费用上限，默认 `50` 元；超限在发任何请求前报错；`0` = 不限。确认预算后显式传入 |
| `--allow-repeat` | 忽略 `--meta` 中同输入+同提示词的既有结果，强制重新生成（默认复用旧结果、0 费用） |
| `--meta` | 追加写入 jsonl：提示词、usage、输出路径/尺寸/模式、估算费用、耗时、`input_md5`、`prompt_sha1`；并作为下次运行的复用索引 |
| `--overwrite` | 允许覆盖已存在输出（与 `--skip-existing` 互斥） |
| `--verbose` | 打印全部请求与完整 `records`/`images`/`usage`（大 batch 默认只给摘要、样本与 `issues`） |
| `--dry-run` | 只校验参数并打印模板提示词、请求规划与估价，不发请求、不扣费；大计划默认 `sample` 5 条 |

- 脚本固定 `watermark=false`、`stream=false`；401/429/400 会返回带提示的中文错误（`{"ok":false,"error":…}`，退出码 2）。批量部分失败时 `ok=false`、成功产物仍落盘、错误列在 `errors`。
- `--plan`/批量汇总：`planned/requests/succeeded/failed/reused/skipped/images_count/cost_estimate_cny/pre_estimate_cny/max_cost_cny/errors`；≤3 张或加 `--verbose` 才返回完整 `records/images/usage/skipped_list/reused_list`，大 batch 只给 `skipped_sample/reused_sample`。
- 复用规则：同一 `--meta` 里查 `(输入 MD5 列表, prompt_sha1, model, size, background)` 都相同的成功记录 → 直接把旧输出复制到新目标，不发请求、不扣费；同一批计划内这几项也完全相同的多行只发一次请求，其余复用首件结果（计入 `reused`）；原文件被删或换提示词则正常生成。输出先写同目录临时文件再原子替换，响应不是有效 PNG/JPEG 时直接报错不落盘。
- 提示词结构、参数边界、模型选型与实测记录见[生成式清字与去挂牌](generation.md)。

## 本地收尾（0 费用）：对齐、纯白归一、导出

```sh
# 单图 + 有同批参考成品：对齐回参考规格，并输出 IoU / 质心漂移 / 面积比
python3 -B scripts/finalize.py --input "$WORK/gen/D019.png" \
  --reference "/path/to/同批交付参考.jpg" --out-dir "$WORK/final" --jpg --overwrite

# 单图无参考：按目标尺寸输出（默认 1088,1600；主体长边约 90%，居中）
python3 -B scripts/finalize.py --input "$WORK/gen/D019.png" \
  --out-dir "$WORK/final" --sizes 1088,1600 --jpg

# 批量收尾（量产用）：一次加载依赖逐张处理，只回紧凑汇总 + --report 留痕
python3 -B scripts/finalize.py --input-dir "$WORK/gen" --strip-suffix _gen \
  --out-dir "$WORK/final" --sizes 1088,1600 --jpg --report "$WORK/final/qc.json"
```

| 参数 | 含义 |
| --- | --- |
| `--input` | 一张或多张生成结果图（白底、不透明）；给多张即批量。脚本不做抠图，透明底请先用 `arkgen.py --flatten-white` 合成白底 |
| `--input-dir` | 批量：处理该目录下匹配 `--pattern` 的图片（非递归） |
| `--pattern` | `--input-dir` 的文件模式，默认 `*.png,*.jpg,*.jpeg`，逗号分隔 |
| `--strip-suffix` | 输出名去掉输入文件名中的该后缀（如 `_gen`：`D019_gen.png` → `D019_1088.png`） |
| `--out-dir` | 必填。输出目录，不存在会创建 |
| `--reference` | 同批参考成品（白底 JPG/PNG），用于按主体包围盒缩放/平移对齐并计算保真指标；**仅单图模式** |
| `--sizes` | 逗号分隔输出尺寸（256–4096，去重）；与 `--reference` 同用且省略时按参考图尺寸输出；无参考时默认 `1088,1600` |
| `--stem` | 输出文件名前缀，默认用输入文件名；**仅单图模式** |
| `--jpg` | 同时输出质量 95 的白底 JPG |
| `--overwrite` | 允许覆盖同名输出；不加时先预检全部冲突、有冲突即报错（不写任何文件） |
| `--report` | 批量：把完整逐图结果（含 `review_note`、`reference_metrics`、`isolated_islands`）写入该 JSON 文件 |

- 处理内容：① 把与画幅连通的近白背景（RGB ≥232 且通道差 ≤18）归一为 `#FFFFFF`；② 用非白主体包围盒对齐参考图并像素级重采样；③ 输出 PNG/JPG；④ 报告未与主体连通的独立块（`isolated_islands`）；⑤ 给出 `auto_verdict`（`pass`/`warn`/`fail`）与 `auto_reasons`。**不联网、不上传、不生成、不调用任何接口、0 费用。**
- 单图输出 JSON：`outputs[]`、`reference_metrics`（`iou`、`centroid_drift_px`、`area_ratio`、`scale`、`reference_bbox`、`generated_bbox_aligned`）、`white`（`corner_means`、`pure_white_ratio`、`background_ffffff`）、`isolated_islands`（`count`、`main_area`、`items[{area,bbox}]`，最多 5 项）、`review_note`、`auto_verdict`、`auto_reasons`、`manual_review_required=true`、`new_credits="0"`、`network=false`、`cutout_applied=false`。
- 批量输出 JSON：`status`（`ok`/`partial`）、`total`、`pass`/`warn`/`fail`、`errors`、`issues_total`、`issues`（非 pass 条目，最多 50）、`error_items`、`report`；≤8 张给 `items`，大 batch 给 `sample`（前 3 条）。条目字段：`input`、`stem`、`auto_verdict`、`auto_reasons`、`outputs`、`outputs_jpg`、`white_ok`、`isolated_islands`、`review_note`。
- `auto_verdict` 规则：`background_ffffff=false`、`iou<0.95`、`area_ratio<0.88 或 >1.15` → `fail`；`iou<0.98`、`centroid_drift_px>3`、`area_ratio<0.95 或 >1.05`、`isolated_islands>0` → `warn`。**只是数值预筛，不替代 6–8x 目检。**
- 退出码：`0` 成功；`2` 输入/参数/输出错误（批量中任一图处理出错时返回 `2`，其余已处理项仍写入并计入汇总）。
- 验收阈值：对齐后 `iou` 目标 ≥0.98（最低 0.95）；`centroid_drift_px` 目标 ≤3（若参考图是清理前带灰影/残片的旧成品，去灰影本身会改变质心，需结合 `iou`、包围盒与目检判断并记录原因）；`area_ratio` 接近 1；`background_ffffff=true`；`isolated_islands.count>0` 时逐块对照原图确认（独立小件保留、生成残片返工）。再按[质检与修边](quality.md)做 6–8x 目检。

## 交付与替换

- 替换交付件前，把旧文件备份到独立目录并保留相对路径；替换后核对两处 MD5/SHA 一致；原图目录不动。
- 批量交付默认同时给完整原图与完整成品两套，源目录、文件名一一对应。
- 失败样例、对照图、提示词与指标留档在独立测试/工作目录，不混入交付目录。

## 离线回归

```sh
python3 -B scripts/ecommerce.py setup
python3 -B -S -m unittest discover -s tests -v
```

测试使用合成图与假 HTTP 响应，不读取真实 Key、不联网、不产生费用；生图效果以实际出图与 6–8x 验收为准。
