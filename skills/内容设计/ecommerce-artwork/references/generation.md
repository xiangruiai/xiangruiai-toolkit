# 生成式清字与去挂牌（所有品类）

适用：交付件里出现任何文字的标签、标牌、吊牌、纸卡、吊粒/绳子/珠子，以及必须靠生成式重绘才能修干净的毛边灰影、外物与背景。目标是在**生成这一步**就得到“没有文字、没有挂牌、像实拍”的纯白底成品，不靠事后涂抹或遮盖。

> 红线：改图只走整图生成式重绘——首选火山方舟 Seedream 5.5 API（`scripts/arkgen.py`，按张计费、先报价），或平台内置图像编辑工具；不调用佐糖，不做本地抠图/本地 matting/OCR 擦字。本地只做对齐、纯白归一、缩放导出与验收。Key 只放本机环境变量或凭据文件，不写入技能包/日志/交付目录。

## 固定流程（生成前 → 生成 → 0 费用本地收尾 → 验收）

1. **生成前（0 费用，先在原图/参考成品上清点）**
   - 列出：商品主体是什么、要保留的细节（花纹、褶皱、流苏、标签本体/边框/缝线、索眼、五金）；画面里所有非商品物（眼镜、镜盒、手、衣架、纸卡、吊牌、绳、珠、吊粒、价格牌、背景杂物）；所有文字所在位置（缝制织标/洗水标/印字布标/印花/挂牌）。
   - 写进下面的提示词清单；提示词只写要清掉什么、要保住什么，不写“保留/重绘文字”。
   - 按唯一图去重报价：每张唯一图只生成 1 次，同内容其他文件位置直接复用。价目与选型见下方“Seedream 5.5 规格与计费”；先运行 `python3 -B scripts/arkgen.py estimate --size 1600x1600 --batches <张数>`，把“张数 × 单价 = 合计人民币”报给用户确认后再批量跑。

2. **生成提示词模板（按图替换方括号里的内容，直接照抄结构）**

   ```text
   Edit image 1 into a clean professional pure-white-background e-commerce product photo showing ONLY the [商品].
   Remove completely: [逐一列出的非商品外物：眼镜、挂牌、纸卡、吊牌、绳子、珠子、吊粒、价格牌、手、衣架、背景杂物…]; everything that is not the [商品] itself.
   The [商品] must remain exactly the same product: same folds, same [pattern/plaid/grain], same colors, same size and position in the frame — do not move, rotate, zoom, crop, mirror or recompose it; keep identical framing.
   All sewn labels / printed marks on the [商品] must be plain blank: completely empty [white / navy / same-color] fabric with no letters, no numbers, no logo, no symbols and no printed text at all; do not draw any text anywhere in the image.
   Keep the silhouette, corners, edges and [流苏/边缘] complete and natural, with individual strands and soft tapered tips; do not shorten, cut, blunt, clump or fuse them.
   Background must be uniform pure white #FFFFFF, no shadow, no gray cast, no halo, no extra objects.
   ```

   - 必含四句：① 只留商品 + 明确列出每个要移除的外物（挂钩挂件/绳/珠要单独写）；② 锁商品：不移动/旋转/缩放/裁切/镜像/重排，保持同一构图与花纹颜色；③ 标签空白、整图不出现任何文字；④ 纯白底、无阴影灰雾。
   - 对毛边灰影再加一句：`remove the gray mesh-like haze over the [fringe] and render clean individual strands with soft tapered tips`。
   - 不要写“保留标签文字 / 重绘小字”，那会把字写成乱码或伪字符。
   - `arkgen.py generate` 的内置模板即按此结构生成：`--subject`（商品）+ `--remove`（分号分隔的外物）+ `--keep`（锁定的商品特征）+ `--fringe`（默认 `fringe, edges`，`none` 去掉该句）+ `--label`（默认“缝制标留白、整图零文字”，`none` 去掉）+ `--extra`（追加句，如流苏灰影句）。特殊品类可用 `--prompt` / `--prompt-file` 直接给全文。

3. **生成（每张一次，不叠轮）**
   - **Seedream 5.5（首选）**：
     ```sh
     python3 -B scripts/arkgen.py generate \
       --input "原图.jpg" --out "$WORK/gen/D019.png" \
       --subject "plaid wool scarf" --remove "…; …" --keep "…" --fringe "fringe" \
       --extra "…" --meta "$WORK/gen/meta.jsonl"
     ```
     默认参数已按实测最优设好（`safe` 值不要乱改）：`model=doubao-seedream-5-5-261028`、`size=1600x1600`、`background=opaque`、`output_format=png`、`response_format=b64_json`、`watermark=false`。可先加 `--dry-run` 看提示词与估价。
   - **批量量产（`--plan`）**：唯一图超过几张就写成计划文件（每行 `input` + 本张的 `subject/remove/keep/fringe/extra` + `out`；JSONL 或 CSV），先 `--dry-run` 逐行校验与汇总估价，再带 `--skip-existing --max-cost-cny <用户已确认预算>` 执行；默认 4 并发，同一 `--meta` 下同图同提示词会复用旧结果（0 费用），同一批内完全相同的行也只请求一次。字段说明与命令见[操作手册](commands.md#生成式重绘seedream-55唯一改图-cli)。
   - **平台内置图像编辑**：按同一模板调用宿主工具（2K 输出）。
   - 出图后立即按下方验收；不达标先查提示词漏项与输入，不用同一模型盲试第三次。

4. **0 费用本地收尾**
   - 运行 `scripts/finalize.py`（见[操作手册](commands.md)），把生成结果对齐回本批参考成品规格、背景归一 `#FFFFFF`、输出 PNG/JPG；
   - 生成模型可能整体缩小约 0.88–0.90 倍并上移十来像素，属构图漂移，必须对齐回本批主体大小和位置；
   - 对齐后的 `reference_metrics` 要一起保存：`iou`（目标 ≥0.98，最低 0.95）、`centroid_drift_px`（≤3；参考为带灰影旧件时去灰影会改变质心，需结合 iou 与目检记录）、`area_ratio`（接近 1）；
   - 把与画幅连通的近白背景归一为 `#FFFFFF`（生成底常在 246–253 之间，不是纯白），边缘保留 1px 抗锯齿；
   - 看 `isolated_islands`：未与主体连通的独立块可能是独立小件，也可能是生成残片（透明底输出更易出现），对照原图确认前不要交付。

5. **验收（逐项，任一不过 = fail 返工，不写进交付）**
   - **零文字**：所有标签、挂牌与原文字位置放大 6–8x 逐字看：不得有任何可读字、残笔、伪字符、糊斑、空洞；标签面要留白且自然（非纯色块/非模糊斑）。
   - **零挂牌**：挂牌、纸卡、吊牌、绳、珠、吊粒全部消失，原位是自然的商品本体或纯白底，不留涂白块或空洞。
   - **保真**：对齐后与原图/参考成品比轮廓 IoU 与质心漂移；格纹、配色、褶皱、标签形状与边框、流苏密度目视一致；没有臆造花纹、logo 或新物件。
   - **白底**：四角与整片背景为纯白 `#FFFFFF`，主体外无残点、灰雾、网格阴影。
   - **边缘**：8x 看流苏/毛边逐根有粗细变化、有尖；16x 复查可疑段；无灰边、白边、毛刺。
   - **独立块**：`isolated_islands` 每一项对照原图归因（保留/返工）。

6. **留痕**：保存提示词原文、模型与响应 usage、估算费用（`--meta` 的 jsonl）、对齐参数与指标、6–8x 对照图、验收结论；失败样例留在独立测试目录，不替换交付件。

## Seedream 5.5 规格与计费（2026-12-22 核对）

- 接口：`POST https://ark.cn-beijing.volces.com/api/v3/images/generations`，`Authorization: Bearer $ARK_API_KEY`。
- `image`：单张传字符串、多张传数组；支持公网 URL 或 `data:image/<fmt>;base64,...`（脚本用后者，单张 ≤30MB，5.5 最多 10 张参考图）。
- `size`：`1K` / `1.5K` / `2K`（默认 2K）或 `宽x高`（总像素 921,600–8,294,400，宽高比 1/16–16；5.0 pro/flash 上限约 4.62M）。**脚本默认 `1600x1600`（2.56M 像素）**：正好覆盖 1600 与 1088 两套交付，且落在最低计费档。
- `output_format`：`png`（默认）/ `jpeg`；`background`：`auto` / `transparent` / `opaque`；**`background=transparent` 必须 `output_format=png`**。
- `watermark`：默认 true（右下角“AI 生成”），**必须 false**；脚本恒为 false。
- `response_format`：`b64_json`（脚本默认，无需再下载）或 `url`（24 小时有效）。
- 未在本流程使用的 5.5 能力：`layer_decomposition`（1 底图 + 最多 99 图层）、`text_recognition`（富文本 OCR）、多轮连续编辑（把上一轮输出当 `image` 再提交，实测 5.5 支持连续改图）；需要透明素材或拆图层时再按官方文档扩展。
- 计费（按响应 `data[].size` 的实际像素，不按请求里的 1K/2K 名字）：
  - 输入图 0.05 元/张（**含第一张**）；
  - 输出图 ≤2,610,000 像素 **0.13 元/张**；2,610,000–4,630,000 像素 **0.23 元/张**；4,630,000–8,300,000 像素 **0.52 元/张**；
  - 2048×2048 = 4.19M → 中档；1600×1600 = 2.56M → 低档；1K/1.5K 同为低档；
  - 单图编辑 1600 方图 = 0.05+0.13 = **0.18 元/张**；2K 方图 = 0.05+0.23 = **0.28 元/张**；
  - 量产参考：950 张唯一图 × 0.18 = **171 元**；默认 4 并发（单张 17–23 秒）约 1.1–1.5 小时跑完；
  - `--max-cost-cny` 默认 50 元，预估总额超过会在发请求前拒绝执行，确认预算后显式传该金额（或 `0` 关闭）；
  - 审核失败/未成功出图不计费；`usage` 里的 tokens 不参与计费；实际以方舟账单为准。
- 其他模型官方基础价（供选型，`arkgen.py models` 可查）：5.0 pro 首张输入免费、第 2 张起 0.02，输出 ≤2.61M 0.30 / 超额 0.60；5.0 flash 输入免费、输出 0.12/张；4.0 输出 0.20/张。**5.5 是目前“质量/价格”最平衡且实测达标的模型。**

## 已知实测（2026-12-22，样本 D019：流苏网格灰影 + 吊牌/绳珠 + 标面文字，原图 1088×1088）

| 配置 | 输出 | 费用(元) | 结果 |
| --- | --- | ---: | --- |
| Seedream 5.5 / `2K` / opaque | 2048×2048 | 0.28 | 达标：挂牌/纸卡/绳珠/眼镜/包/沙发/地板全消失、缝制标留白无字、流苏灰影清除、四角 251–255、主体占比 0.729；流苏 8x 逐根有尖 |
| Seedream 5.5 / `1600x1600` / opaque（手写提示词） | 1600×1600 RGB | 0.18 | 达标：与 2K 同等干净；主体占比 0.726；标签放大 2x→4x 无任何字形/残笔（仅缝线针脚点）；四角 252–255 |
| Seedream 5.5 / `1600x1600` / opaque（`arkgen.py` 内置模板） | 1600×1600 RGB | 0.18 | 达标：构图/标签/流苏与手写版一致；`finalize.py` 出 1600/1088 两套，`white.background_ffffff=true`、`pure_white_ratio≈0.666`、`isolated_islands.count=0`；单次 17–23 秒 |
| Seedream 5.5 / `1600x1600` / transparent ×2 | 1600×1600 RGBA | 0.18/次 | 透明通道正常（α=0 占 66%，α=255 占 32%，过渡 1.3%）；1 次干净，1 次在左下出现 1 块 1738px 的斜线残片（`isolated_islands` 可稳定报出）；透明底同样会有孤立残片风险 |
| Seedream 5.0 flash / `1600x1600` / opaque | 1600×1600 RGB | 0.12 | 可用但不推荐：外物/文字去除与白底正常，但流苏毛股更毛糙、局部缠结粘连、织纹噪点更重（8x 明显）；省 0.06 元不值 |
| 平台 `hy-image-3.5` 2K（历史） | 2K | 2.18 算粒≈0.17 | 达标；平台计费，输出需同走 finalize |

结论：
1. Seedream 5.5 配模板提示词可一次把“挂牌 + 文字 + 外物 + 灰影”从成品中拿掉，且标签留白与流苏自然度明显优于其他候选；**默认 `1600x1600` + `opaque` 即 0.18 元/张，是当前最优性价比**。
2. 输出必有 0.88–0.90× 缩放/位移与轻微细节重绘（本次 1600 输出主体占比稳定在 0.726–0.729、位置一致，不同次之间轮廓 `iou≈0.98–0.99`），必须经过对齐、纯白归一与 6–8x 验收，不能直接当交付件。
3. `background=transparent` 会在约半数实测中出现孤立小残片，白底交付不要用透明底；需要透明素材时用 `--flatten-white` 或 `finalize.py` 并逐块确认 `isolated_islands`。
4. 实测 `watermark=false` 生效，输出无“AI 生成”角标；切勿开启水印。
5. 透明底 / 非白底替代：透明底合成到白底后四角为 255 纯白，可作应急方案。
