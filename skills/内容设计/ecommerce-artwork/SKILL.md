---
name: ecommerce-artwork
description: 电商美工与商品图片处理总入口（生成式重绘版）。凡涉及任意品类商品图的白底成品、精修、零文字、去挂牌、毛边灰影修复、对齐回原规格、批量验收与交付，都使用本技能。首选火山方舟 Seedream 5.5（doubao-seedream-5-5-261028）API 做整图生成式重绘，支持单/多参考图、透明底与精确控制输出像素；没有 Key 或用户指定时走平台内置图像编辑工具。生成后由本地 0 算粒完成对齐、纯白归一、缩放导出与 6–8x 验收；支持 --plan 批量计划、断点续跑、预算上限与批量收尾自动预判；不做本地抠图、不调用佐糖。所有品类按同一成品效果标准：零文字、零挂牌、轮廓自然、白底 `#FFFFFF`、纹理连续、构图保真。支持去重报价、按张计费确认、低 token 流程和质检。
license: MIT
---

# 电商美工

所有商品美工任务都先走本技能，包括服装、鞋帽、包袋、配饰、家居、数码、美妆、玩具等任意品类；不得用通用图片处理技能或临时脚本替代。以用户已给图片和范围为限，不扫描无关目录。

**优先级：主体完整 > 成品干净自然（零文字、无挂牌、轮廓、白底、边缘、纹理） > 不臆造实物、不重排构图 > 不浪费费用 > 少看少读省 token > 速度。**

## 0. 路线红线（v3.1.0 起）

- **不做本地抠图/本地 matting**：不用阈值、色差、连通块、蒙版、OCR 涂抹或拼稿去“猜主体/擦文字”，也不提供透明底稿的本地制作。
- **不用佐糖**，不调用任何抠图/擦除接口，不做打码式遮盖（涂白、模糊、马赛克、盖章）。
- 改画面内容（零文字、去挂牌、去外物、毛边灰影）只走**整图生成式重绘**，二选一：
  1. **火山方舟 Seedream 5.5 API**（首选，`scripts/arkgen.py`，按张计费，见第 2、7 节）；
  2. 用户指定或没有可用 Key 时，用**平台内置的图像编辑/生成工具**，按[固定提示词](references/generation.md)执行。
- 生成后只做 0 算粒本地收尾（对齐、纯白归一、缩放导出、验收），不得把生成结果直接当交付件。
- API Key 只从环境变量 `ARK_API_KEY` 或本机凭据文件读取（`~/.workbuddy/credentials/ark.json` 等，权限 600）；**绝不把 Key 写进技能包、提示词、日志、对话回复或交付目录，也不打印 Key**。用户未提供 Key 时不索要、不硬编码，改走平台内置工具。
- 若两种生成手段都不可用，只做本地 0 算粒的整理、去重、联系表与验收，并把“无法生成式清字/去挂牌”如实说明，不倒退回打码式处理。

## 1. 先识别，再去重报价

1. 对整批图片先运行一次零算粒预检：
   ```sh
   python3 -B scripts/recognize.py --folder "/path/to/products" --recursive --work "/path/to/private-workspace"
   ```
   它生成 25 张一页的联系表 `sheets.directory/sheet-*.jpg` 与 `sheets.index`，不改原图、不上传。需要品类/眼镜/人物等提示时可加 `--vision`（本机 macOS Vision，逐张较慢，仅作线索）。
2. 看联系表确认并在内部记录：商品品类；主体数量；本体、可拆部件、外挂标签、流苏、带子、小配件、无关外物；所有文字位置（缝制标、印花、挂牌/吊牌/纸卡/绳珠）；遮挡、裁切、背景复杂度。只对疑点看原尺寸单图，不逐张读全部大图。
3. 本地 0 算粒去重：相同内容只生成一次（如 `md5 -r` 归并）；重复文件位置共用同一份生成结果。
4. 判定哪些唯一图需要生成式重绘：有文字、有外挂挂牌、毛边灰影、画面外物、非纯白背景等。干净且已合规的图不生成。
5. 报价：汇总“需生成唯一图张数 × 单价”，运行 `python3 -B scripts/arkgen.py estimate --size 1600x1600 --batches <唯一图张数>` 取准确估算，把张数、单价、合计人民币报给用户确认后再批量执行。**批量一律用下方 `--plan` 计划文件**（每张唯一图一行、各自提示词）；`--max-cost-cny` 默认 50 元，预估超过会在发请求前报错，确认后显式传用户已确认的预算（或 0 关闭上限）。实测价（2026-12-22，官方基础价，元）：
   - Seedream 5.5 单图编辑 `1600x1600`（256 万像素，落低档）：**0.05 + 0.13 = 0.18 元/张**（推荐默认）；
   - Seedream 5.5 单图编辑 `2K`（2048×2048，419 万像素，中档）：**0.05 + 0.23 = 0.28 元/张**（仅当交付需要 ≥2048 方图时用）；
   - 多参考图：每多 1 张输入 +0.05 元；透明底与不透明同价；
   - 平台内置 `hy-image-3.5` 2K 编辑约 **2.18 算粒/张（≈¥0.17）**，作为无 Key 时的等价备选。

## 2. 生成式重绘（唯一改图方式）

### 2.1 Seedream 5.5（首选，`scripts/arkgen.py`）

- 默认参数已按实测最优设好：`--model doubao-seedream-5-5-261028`、`--size 1600x1600`、`--background opaque`、`--output-format png`、`--response-format b64_json`、`watermark=false`（脚本恒关水印，不暴露开启项）。**不要传 `--size 2K` 除非确实需要 2048 输出**，2K 单价 0.23 元比 1600 档贵 0.10 元。
- 推荐单张命令（先 `--dry-run` 看提示词与估价，再去掉 `--dry-run` 真跑）：
  ```sh
  python3 -B scripts/arkgen.py generate \
    --input "/path/to/orig.jpg" --out "$WORK/gen/D019.png" \
    --subject "plaid wool scarf" \
    --remove "brown-lens sunglasses; printed fashion photo card; hanging paper tag with string and round white bead; black handbag; gray woven sofa; wooden floor" \
    --keep "same plaid pattern, same gradient from dark gray to light gray, same folds, same rolled top edge, same size and position in the frame" \
    --fringe "fringe" \
    --extra "Remove the gray mesh-like haze over the fringe and render clean individual strands with soft tapered tips." \
    --meta "$WORK/gen/meta.jsonl"
  ```
  内置模板按[生成式清字与去挂牌](references/generation.md)拼装英文提示词：只留商品、逐项列移除物、锁同一商品与构图、标签留白整图零文字、流苏完整自然、纯白底；`--label none` / `--fringe none` 可去掉对应句，`--label "自定义句"`、`--prompt`、`--prompt-file` 可覆盖；`--extra` 追加一句（如流苏灰影）。
- **批量（量产主路径）：`--plan` 计划文件**。每张唯一图一行（JSONL 或 CSV，字段 `input` 必填、`subject` 或 `prompt` 二选一，其余 `remove/keep/label/fringe/extra/out/model/size/background/skip` 可选），每行各自一套提示词与输出路径；相对路径相对计划文件所在目录：
  ```json
  {"input": "orig/D019.jpg", "subject": "plaid wool scarf", "remove": "sunglasses; hanging paper tag with string and bead; wooden floor", "keep": "same plaid pattern, folds, rolled top edge, colors", "fringe": "fringe", "out": "gen/D019.png"}
  ```
  量产三步：
  1. `generate --plan "$WORK/plan.jsonl" --out-dir "$WORK/gen" --meta "$WORK/gen/meta.jsonl" --dry-run`：0 费用校验全部行（缺图/缺字段/输出冲突在任何请求前报错），返回 `to_generate`、`estimate.total_cny` 与最多 5 条 `sample`（不刷屏）。
  2. 把“待生成张数 × 0.18 元 = 合计”报给用户确认；执行时加 `--skip-existing`（已存在输出直接跳过，断点续跑）与 `--max-cost-cny <已确认金额>`（默认 50 元，预估超限会在发请求前报错，0=不限）。默认 4 并发，官方限流 50 IPM。
  3. `--meta` 始终传同一份 jsonl：相同输入 MD5 + 同提示词 + 同模型/尺寸/背景的成功记录会自动复制旧结果到新目标（计入 `reused`、0 费用）；同一批内完全相同的行也只请求一次、其余复用首件结果。确需重抽同一提示词才加 `--allow-repeat`。汇总里 `skipped`/`reused`/`failed` 一目了然；大 batch 默认只打印摘要与样本，`--verbose` 才展开全部（950 张不要开）。
- 小批量快捷：`--input a.jpg b.jpg ... --out-dir "$WORK/gen"`（共用同一套提示词，输出 `<stem>_gen.png`）；多张参考图融合/多角度：加 `--bundle` 且只给 `--out`（最多 10 张参考图），计划行也可把 `input` 写成数组。已存在输出默认拒绝覆盖（先查再花钱），确认后才加 `--overwrite`（与 `--skip-existing` 互斥）。
- 透明底：仅当用户需要透明素材时加 `--background transparent --output-format png [--flatten-white]`。实测透明版主体局部会出现孤立残片（见 generation.md），必须靠 `finalize.py` 的 `isolated_islands` 与目检确认；**白底交付默认用 `opaque`，不要用透明底**。
- 模型选择：默认 5.5；`arkgen.py models` 可看全部价表。实测 `5.0 flash`（0.12 元/张）更便宜但流苏/纹理稳定性明显低于 5.5（差 6 分钱），只在预算极度敏感的大批量作备选；`5.0 pro` 更贵（0.30 元起）不推荐。
- 提示词禁止写“保留/重绘文字”，禁止把品牌字画成别字；每张唯一图只生成一次，不盲试多轮；同一内容其他位置复用结果；失败/不达标件留在独立测试目录，不算交付。

### 2.2 平台内置图像编辑（无 Key 或用户指定时）

- 用宿主内置图像编辑/生成工具按同一模板提示词重绘（2K 输出），不传外部接口。

### 2.3 共同铁律

- 整图生成模型常有约 0.88–0.90× 缩放、十来像素位移、背景 246–253 非纯白与轻微细节重绘（Seedream 5.5 实测 1600 输出主体占比约 72.6%、白底 251–255）；生成结果**不能直接交付**，必须进入第 3 节本地收尾与第 4 节验收。
- 不得借生成重排构图、改变商品颜色/数量、添加不存在的结构、logo 或新物件；原图被遮挡、截断或太模糊时只如实说明需补拍，不臆造。

## 3. 本地 0 算粒收尾

单图（有同批参考成品时）：
```sh
python3 -B scripts/finalize.py --input "/path/to/gen.png" --reference "/path/to/同批参考成品.jpg" \
  --out-dir "/path/to/final" --jpg --overwrite
```
批量（新批次无参考成品，一次加载依赖、逐张处理并给自动预判）：
```sh
python3 -B scripts/finalize.py --input-dir "$WORK/gen" --strip-suffix _gen \
  --out-dir "$WORK/final" --sizes 1088,1600 --jpg --report "$WORK/final/qc.json"
```
- 批量模式：`--input a.png b.png` 或 `--input-dir` + `--pattern`（默认 `*.png,*.jpg,*.jpeg`）；不支持 `--reference`/`--stem`。若生成文件是默认名 `<stem>_gen.png`，加 `--strip-suffix _gen` 才会输出 `<stem>_1088.*`；计划里已自定义 `out: gen/D019.png` 则无需该参数。先预检全部输出冲突，再开始写文件。
- `finalize.py` 做四件事：把与画幅连通的近白背景归一为 `#FFFFFF`；按参考图主体包围盒缩放/平移对齐；输出 PNG/JPG 并打印 `reference_metrics`（`iou`、`centroid_drift_px`、`area_ratio`、`scale`）与四角底色；用 `isolated_islands` 报告未与主体连通的独立块。**不做抠图、不生成、不联网。**
- 不传 `--sizes` 且给了 `--reference` 时，按参考成品尺寸输出对齐后的成品；需要另出规格时加 `--sizes 1088,1600`（每个尺寸主体长边约 90%、居中）。
- 每次结果都带 `auto_verdict`（`pass`/`warn`/`fail`）与 `auto_reasons`。规则：`background_ffffff=false`、`iou<0.95`、`area_ratio` 超出 0.88–1.15 → `fail`；`iou<0.98`、`centroid_drift_px>3`、`area_ratio` 偏离 0.95–1.05、`isolated_islands>0` → `warn`。批量 stdout 只给 `pass/warn/fail` 计数、`issues`（非 pass 列表）、`sample`（大 batch 前 3 条）与 `status`；完整逐图结果在 `--report` 文件。**`auto_verdict` 只是自动预筛，不能替代 6–8x 目检。**
- 新批次没有参考成品时，省略 `--reference`，默认输出 1088 与 1600 两套方图（`--sizes` 可改，256–4096），同时看 `white.background_ffffff`、`pure_white_ratio` 与 `isolated_islands`。
- 替换交付件前先备份旧件到独立目录并保留相对路径，替换后核对 MD5/SHA；不得覆盖原图。

## 4. 零文字与去挂牌硬标准（所有品类）

交付件（成品/美化后）**不得出现任何文字**：可读字母、数字、汉字、品牌 logo、印花字、价格、条码数字、乱码伪字符一律算缺陷。所有品类同一口径，在生成这一步一次做对：

1. **缝制织标 / 洗水标 / 印字布标**：保留标体、边框与缝线，标面做成**自然空白**（纯布面/织纹延续）。禁止纯色覆盖、模糊、马赛克、涂抹、盖章、高斯糊斑等“打码式”处理；必须由生成式重绘得到干净自然的空白标面。
2. **外挂挂牌 / 吊牌 / 纸卡 / 价格牌 / 吊粒·绳·珠子**：整块移除（含绳、珠、吊粒），原位自然续接商品本体或纯白底；不得只涂白、糊掉或留空白挂牌。必须由生成式重绘完成，本地只做对齐、纯白归一与验收。
3. **本体印花/印字**：同口径清成空白或移除文字，不臆造新字、不把品牌画成别的字。
4. **禁止**：把文字涂白/糊掉/马赛克/色块遮盖当作已处理；把带文字的标签、吊牌、纸卡当“主体细节”保留；在提示词里要求“保留/重绘原文字”；用 OCR 手擦留下一半残笔或糊斑。
5. **验收**：所有标签、挂牌与曾在文字的位置放大 **6–8x 逐字检查**：有任何可读字、残笔、伪字符、糊斑、空白块边缘脏、挂牌/绳珠残留 → `fail` 返工；同时复核标签形状/边框未被删、商品未被重排、白底纯白。`finalize.py` 的 `auto_verdict=pass` 只是数值预筛，不代表已通过，6–8x 目检不可省略。

## 5. 全品类成品效果标准（硬性验收）

1. **主体完整**：本体、可拆部件、标签本体（标面留白无字）、流苏、带子、提手、小配件、印花结构都保留；用户没要求去除的配件不删。
2. **轮廓平滑连续**：无外物残片、残楔、残点、短凸起、锯齿台阶；原图本身的结构起伏保留；放大到像素级看边缘过渡自然；`isolated_islands.count > 0` 时必须逐个对照原图确认是独立小件还是残片。
3. **边缘自然**：1–2px 抗锯齿过渡；无白边、白底晕、深色/异色边缘带；浅色、半透明、反光材质不过曝、不缺边；流苏逐根有粗细变化、有尖。
4. **纹理连续**：格纹、配色、褶皱、织纹与标签边框一致；无拉伸、重复块、糊块、臆造花纹。
5. **白底纯净**：背景严格纯白 `#FFFFFF`；主体外无散点、残片、灰色残影、网格状阴影或灰晕。
6. **构图与规格**：尺寸、留白、居中、主体占比符合本批规格；对齐后轮廓 `iou` 目标 ≥0.98（最低 0.95）、质心漂移 ≤3px、面积比接近 1；不裁切、不变形、不改变商品数量与配色。
7. **验收留痕**：每张有改动的成品都保存提示词、模型与费用（`--meta`）、对齐参数与指标、6–8x 对照图、验收结论；`fail` 不交付，`warn` 逐项确认后再决定。

## 6. 交付与留痕

- 批量先看 `sheets.directory` 联系表，只对异常项目打开大图；抽样覆盖不同背景/品类，不能只看首张。
- 对照原图检查完整轮廓和部件数量、文字/挂牌位置、标签形状、流苏、透明/反光边缘、分离小件。发现问题标为具体缺陷，不宣称合格。
- 批量商品交付默认保留原件，并同时提供**完整原图与完整成品两套**，沿用源目录和文件名，成品只替换对应处理图，其余保持原图；不要只交有改动的子集，除非用户明确只要子集。
- 说明实际生成张数、复用张数、跳过张数、实际/估算扣费与本地处理数；`ready_for_review`/`auto_verdict` 只表示已生成或数值预筛通过，仍需 6–8x 目检。
- 批量只读汇总字段（`succeeded/failed/reused/skipped`、`cost_estimate_cny`、`pass/warn/fail`、`issues`）；细节查 `--report` 文件或 `issues` 里的具体项，不要贴全量 `records`。
- 不为省 token 跳过目检，也不为目检逐张输出整份 JSON；同一疑点多图拼一张对照页查看。

## 7. 成本阶梯（0 费用优先）

| 层级 | 手段 | 单张成本 | 什么时候用 / 限制 |
| --- | --- | --- | --- |
| L0 | 去重、复用同一生成结果、`recognize.py`、`finalize.py` 对齐/纯白/缩放、6–8x 目检 | 0 元 | 永远最先做 |
| A1 | Seedream 5.5 `1600x1600` 单图编辑（`arkgen.py` 默认） | **0.18 元/张**（输入 0.05 + 输出 0.13） | 默认首选：交付规格 ≤1600 方图时；质量实测达标 |
| A2 | Seedream 5.5 `2K`（2048×2048） | 0.28 元/张（输入 0.05 + 输出 0.23） | 需要 ≥2048 大图或细节极密时；更贵 0.10 元 |
| F | Seedream 5.0 flash（1600 档） | 0.12 元/张 | 预算极度敏感的大批量备选；流苏/纹理稳定性低于 5.5，需更严验收 |
| G | 平台内置图像编辑（`hy-image-3.5` 2K 约 2.18 算粒 ≈¥0.17） | 2.18 算粒/张（单张上限 4） | 无 Ark Key 或用户指定平台工具时 |

- 先汇总“唯一图张数、重复复用数、预计算粒/金额（`arkgen.py estimate`）”再批量跑；报价未确认前不调用任何收费生成。
- 生成后验收不过：先查提示词漏项与输入是否带入了不该带入的杂物/文字，再决定是否重跑；不把失败件当交付。
- 所有计费以火山方舟账单/平台算粒流水为准；`cost_estimate_cny` 只是按官价的估算。

## 8. 安装、环境与自检

- 首次执行 `python3 -B scripts/ecommerce.py setup`：返回 `skill_version`、`dependencies`（Pillow/NumPy/SciPy 是否就绪）、`ark_api`（`configured`、`key_source`、`default_model`、`default_size`、`default_unit_cny=0.18`、`default_concurrency=4`、`default_max_cost_cny=50`，不含 Key 明文）、`local_cutout=false`、`zuotang_api=false`。缺依赖时先征得用户同意再安装 `pip install Pillow NumPy SciPy`，复检后再处理。
- 配置 Ark Key（三选一，均由用户本机完成，技能不代填）：环境变量 `ARK_API_KEY`；文件 `~/.workbuddy/credentials/ark.json`（`{"api_key":"..."}`，`chmod 600`）；或 `ECOMMERCE_ARK_KEY_FILE` 指向的凭据文件。
- `recognize.py` 的联系表需要 Pillow；`--vision` 的品类提示需要 macOS Swift/Vision，不可用时直接看联系表。`finalize.py` 需要 Pillow/NumPy/SciPy。`arkgen.py` 只用标准库（仅 `--flatten-white` 需要 Pillow）。
- 不把私有工作目录、交付目录或多人共享盘当运行目录；不要把系统工具、Key 或凭据写进交付目录、技能包或日志。

## 9. Token 使用纪律

- 先联系表识别，再按组抽样放大，不逐张调用视觉；整批通常 1 次识别、1 次报价、1 次生成、看每页联系表，只有风险项看大图。
- CLI 优先看摘要字段；不要把整份 JSON、长日志或大量 OCR 小字贴回上下文。需要细节时只查对应路径、CSV 行和一个疑点。
- 不在每张图前重复 `setup`、哈希盘点或读取脚本源码；复用同一 `--work`。同样内容先去重再报价。
- 批量统一用 `--plan` + `--meta` + `--report`：stdout 看计数与 `issues`，不贴大 JSON、不开 `--verbose`、不逐张 `dry-run`；`--dry-run` 大计划默认只回 5 条 `sample`。失败项按 `issues` 定向重跑，成功件靠 `--skip-existing` 跳过。
- 不加载无关参考；需要提示词、验收或命令细节时再读对应参考文件。
