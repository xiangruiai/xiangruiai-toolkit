# 电商美工（生成式重绘版）

适用于服装、围巾、鞋帽、包袋、配饰、家居、数码、美妆、玩具等任意商品。把商品原图交给能读写本地文件、运行脚本的 Agent：先本地 0 费用识别与去重，判定需要处理零文字/去挂牌/毛边灰影的唯一图；再用**火山方舟 Seedream 5.5 API**（首选，`scripts/arkgen.py`）或平台内置图像编辑工具按固定提示词做整图生成式重绘；最后由本地 0 费用脚本对齐、纯白归一、缩放导出并做 6–8x 验收。默认交付完整原图与完整成品两套，保留原件。批量时用 `--plan` 计划文件驱动（逐图提示词、断点续跑、费用上限、meta 自动复用），再用 `finalize.py --input-dir` 一次收尾并给出 `auto_verdict` 预判。

**不做本地抠图/本地 matting，不用佐糖；改图只走生成式重绘。** 所有品类按同一成品效果标准验收：**零文字、零挂牌、主体完整、轮廓自然、边缘自然、纹理连续、白底 `#FFFFFF`、构图保真**。优先级是**主体完整 > 成品干净自然 > 不臆造/不重排 > 不浪费费用 > 省 token**。

## 安装

需要 Python 3.9+；本地收尾需要 Pillow、NumPy、SciPy（`arkgen.py` 只用标准库）。安装器只复制本目录并运行自检，不联网、不上传图片。

```sh
python3 -B install.py --agent codex
python3 -B install.py --agent claude
python3 -B install.py --agent gemini
# 或指定 skills 父目录
python3 -B install.py --dest "/path/to/skills"
```

装好后运行 `python3 -B scripts/ecommerce.py setup`，检查 `skill_version`、`dependencies.ready` 与 `ark_api.configured`。缺依赖时经用户同意执行 `python3 -m pip install Pillow NumPy SciPy` 后复检。若目标位置已是指向本目录的软链，安装器会直接识别为已安装（不改链接、不复制）；指向其他目录的软链会被拒绝并要求先核对。

### 配置火山方舟 Key（可选，但推荐）

Key 只放本机，不写进技能包/交付目录。三选一：

1. 环境变量：`export ARK_API_KEY="..."`；
2. 凭据文件：`~/.workbuddy/credentials/ark.json`，内容 `{"api_key":"..."}`，`chmod 600`；
3. `ECOMMERCE_ARK_KEY_FILE` 指向自定义凭据文件。

脚本与自检只报告“是否已配置 + 来源”，永不打印 Key。没有 Key 时自动走平台内置图像编辑工具或只做本地收尾。

## 装好后这样说

| 对 Agent 说 | 会发生什么 |
| --- | --- |
| “先识别这个文件夹里有什么商品、哪些有吊牌和文字” | 本地生成 25 张一页联系表与风险提示，0 费用、不上传 |
| “把这些图的标签文字和挂牌处理干净” | 本地去重 → `arkgen.py estimate` 报“张数 × 0.18 元”等 → 确认后 Seedream 5.5 `1600x1600` 生成（watermark=false）→ `finalize.py` 对齐/纯白归一 → 6–8x 验收 |
| “这 100 张每张提示词不一样，帮我批量跑” | 写 `plan.jsonl`（每张一行 `input/subject/remove/keep/fringe/extra/out`）→ `generate --plan --meta --skip-existing --max-cost-cny <确认预算>`（默认 4 并发）→ `finalize.py --input-dir --strip-suffix _gen --report qc.json` → 只看 `pass/warn/fail` 与 `issues` |
| “跑到一半断了/有几张要重跑” | 加 `--skip-existing`：已存在输出跳过不扣费；同图同提示词再由 `--meta` 自动复用旧结果，只补跑缺的 |
| “这张生成图边缘不够白/位置偏了” | 只做 0 费用本地收尾，不重新生成、不抠图 |
| “这张要透明底素材” | `arkgen.py --background transparent --output-format png --flatten-white`，并用 `isolated_islands` 逐块确认无残片 |
| “把两张图参考着合成一张/换个背景” | `arkgen.py --bundle` 多参考图（最多 10 张）或 `--background` 选项；同样先估再跑 |
| “检查这批成品合不合格” | 按 7 条硬标准逐项验收：零文字/零挂牌 6–8x、IoU/漂移、白底、独立块、流苏与纹理、规格 |
| “交付时原图和成品都要” | 完整原图与完整成品两套，源目录与文件名一一对应 |

## 成本与红线（2026-12-22 官方基础价）

| 处理内容 | 预计消耗 | 说明 |
| --- | ---: | --- |
| 去重、识别联系表、对齐、纯白归一、缩放导出、目检 | 0 元 | 本地完成，不联网 |
| Seedream 5.5 `1600x1600` 单图编辑 | **0.18 元/张**（输入 0.05 + 输出 0.13） | 默认首选；交付 ≤1600 方图；实测达标 |
| Seedream 5.5 `2K`（2048×2048） | 0.28 元/张（输入 0.05 + 输出 0.23） | 仅需 ≥2048 大图时 |
| Seedream 5.0 flash（1600 档） | 0.12 元/张 | 更便宜但流苏/纹理明显不稳，仅批量预算极紧时备选 |
| 平台内置图像编辑（`hy-image-3.5` 2K） | 约 2.18 算粒/张（≈¥0.17） | 无 Key 或用户指定平台工具时 |

- 计费按输出实际像素档位（≤261 万 0.13 / ≤463 万 0.23 / ≤830 万 0.52），多参考图每张 +0.05；`watermark` 恒为 false，审核失败不计费。
- 每次扣费前先报“需生成张数 × 单价 = 折合人民币”，等用户确认再批量跑；之前的授权不代替本次确认。
- 量产建议：小批量先 `estimate`，批量直接对 `--plan` 做 `--dry-run`（0 费用校验 + 汇总估价）；执行时 `--max-cost-cny` 默认 50 元（超限发请求前报错），确认后显式传已确认金额。950 张唯一图 ≈ **171 元**、默认 4 并发约 1.1–1.5 小时；中途中断加 `--skip-existing` 续跑（已成功不再扣费）。
- 实测（样本 D019）：5.5 生成后挂牌/纸卡/绳珠/眼镜/包/沙发/地板全消失、缝制标留白无字、流苏灰影清除且逐根自然、背景需本地归一为 `#FFFFFF`；透明底两次实测中一次出现孤立残片，故白底交付默认用 `opaque`。
- 平台内其他模型实测更贵且保真不稳（`minimax-image-h3` 1K 约 6.35 算粒、`hy-image-3.5-preview` 1K 约 7.26 算粒）；佐糖与本地抠图按红线不使用。

## 使用和维护

- [Agent 操作指令](SKILL.md) · [命令与操作手册](references/commands.md)
- [质检与验收](references/quality.md) · [生成式清字与去挂牌（固定提示词与实测）](references/generation.md)
- 本目录单独采用 [MIT 许可证](LICENSE)，个人和公司均可商用、修改和分发。分发时保留版权和许可声明。
