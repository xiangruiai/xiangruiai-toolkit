# 佐糖中国 API 选择与计费

核对日期为 2026-12-20。调用之前按[官方算粒说明](https://picwish.cn/credit-cost)和单项文档复核价格与输入限制，实付再看任务记录与账户差额。接口版本或价格变了要同步更新 `ROUTES`、`scripts/pricing.py` 的 `PRICE_DATE`、`PACKS`、`REFERENCE` 和估算逻辑和测试后重新报价。下表为接口约定，未逐项做收费实测。

## 已接入的操作

API 前缀为 `https://techsz.aoscdn.com/api/tasks/visual/`。¥ 是人民币金额，以下数字均为每次成功的算粒。

| 操作名 | 接口和参数 | 算粒 | 使用条件 |
| --- | --- | ---: | --- |
| `local` | 本地合成 | 0 | 已有透明底稿，先核真实边缘 |
| `cutout` | [segmentation](https://picwish.cn/background-removal-api-doc) · `type=object` | 0.5 | 净底首选。返回原尺寸 PNG，额外取蒙版 |
| `person` | 同上 · `type=person` | 0.5 | 明确保留人物，非服装主图慎用 |
| `correct` | [correction](https://picwish.cn/smart-crop-api-doc) · `type=4` | 3 | 商品校正兼去背景。`type=3` 只校正。结果可能改变方向和边距 |
| `retouch` | [retouching-collection](https://picwish.cn/retouching-collection-api-doc) · `type=1` | 3 | 普通通用，必要时限定同尺寸灰度蒙版，检查纹理、轮廓和字样 |
| `transparent / metal / matte / fabric` | 同上 · 依次为 `type=3 / 4 / 9 / 14` | 5 | 透明制品、金属、哑光、服装去皱。透明制品精修与生成透明底稿用途不同 |
| `erase` | [inpaint](https://picwish.cn/remove-objects-api-doc) | 1 | 仅处理确认可移除的局部，白删黑留。脚本只接受同尺寸二值 PNG，白区不超过一半 |
| `enhance` | [scale](https://picwish.cn/photo-enhancer-api-doc) · `type=clean, scale_factor=1` | 2 或 3 | 输入最长边至 2048 为 2，超出至 4096 为 3。只换尺寸时用本地等比缩放 |
| `clothes` | [r-clothing-segmentation](https://picwish.cn/clothing-segmentation-api-doc) · `class_type=1` | 3 | 取 `clothes_masks` 灰度结果，含饰品语义，注意误收锁扣、包和配件 |
| `translate-ja` | [image-translator](https://picwish.cn/image-translator-api-doc) · `target_language=JPN` | 5 | 取 `image_url`。原文清楚、版式可重用时优先本地重排并核数字 |

- 抠图类型只能省略自动识别或选 `object/person/stamp`。`product` 不在此枚举内。`output_type=1` 同取前景和蒙版，`return_type=1` 返回下载位置，`crop=0` 保留原坐标，`format=png` 优先保住透明度。自动和物体模式可能因原片而异，无需每张各跑一次。
- `outline_border=0` 保持基础价。开启描边变为 1 算粒。白底在本地将透明图贴到 RGB 全为 255 的底上。不要从有损的白底 JPEG 逆推蒙版。能取得 PNG 透明度时优先用它，单独的蒙版下载有可能是 JPEG。
- 精修漏传 `type` 会默认高级通用 7。普通模型的材质与线条默认强度分别是 37 和 60，范围均为 0 到 100。脚本固定普通类型，沿用官方强度。精修蒙版取灰度大于零区域，细小的灰边也可能触发重绘。保留实物印花、文字和格纹时先避开相应区域。
- 基础消除笔也允许 `rectangles`，至多 50 个框。固定角上的非商品文字可以先判位置再处理。脚本选择更好圈定的蒙版模式。该蒙版与本地 `matte.cjs` 的黑白语义正好相反。纯背景物件会随抠图一起消失，通常无需另付 1 算粒。

## 可评估的其它接口

本节只列选型建议，脚本不会自动调用。

| 需求 | 核价结果 | 节省办法 |
| --- | --- | --- |
| [生成背景](https://picwish.cn/background-generator-api-doc) | 输入为透明 PNG，参数页写一次 1 或 2 张，默认 2，分别扣 3 或 6 | 确需场景试稿就明确只要 1 张。计费页另列 3、4 张价格，不能据此假定端点接受 |
| [电商套图](https://picwish.cn/listing-image-api-doc) | 卖点成功 2，提示词成功 10，再按成功图片收费，电商 2.0 每张 3，电商 3.0 或通用每张 5 | 只需要白底就不走套图。若确要做，复用 24 小时内的 `request_id`，检查 `results[].status` 和 `use_point`，保留成功图。生成 3 张 3.0 合计 27，不能漏算前两步 |
| [OCR](https://picwish.cn/smart-ocr-api-doc) 与翻译 | OCR 1，整图翻译 5 | 有结构化表或已经核对的词表时直接本地出图。OCR 只能取字，不能代替翻译和排版 |
| [其它服务](https://picwish.cn/credit-cost) | 高级消除笔 6，基础全屏去水印 2，无损放大 3，压缩依尺寸 1 或 2 | 已有无标同款原片优先换源。单纯转码、压缩、画布调整在本地完成。未见商品精修可免费预览的承诺 |

## 网络与费用核验

- 认证仅发往 `techsz.aoscdn.com`，请求头 `X-API-KEY`。用 HTTPS，校验证书，不跟重定向。余额走 `GET /api/customers/package-credits`，按包看 `remaining_credits` 及到期时间。使用 `multipart/form-data` 提交本机二进制，避免公开托管原图。原文件内可能有 EXIF 和定位信息，提交前先确认是否应对工作副本去除。
- 选异步 `sync=0`。创建成功立刻持久化 `task_id`，然后向同接口追加 `/{task_id}` 发 GET。每秒左右轮询。抠图、智能切边、消除、清晰化为 60 秒，服装分割 120 秒，精修、翻译 180 秒。按[状态码](https://picwish.cn/states)同时检查 HTTP、JSON `status` 和 `data.state`。只有 `state=1` 接受结果，负值停查，0 和其它正值继续等。同步 `sync=1` 可减少小任务轮询，脚本统一用异步保留恢复依据。
- [总览](https://picwish.cn/api)给出默认 2 QPS，[常见问题](https://picwish.cn/qa)给出万物抠图 5，其余 2。本实现把同批创建、轮询和余额查询共用约每秒两次的调度。只读请求遇 429 或暂时网络问题有限退避，遵守可解析的重试秒数。创建请求出现错误或超时保留现场，不自动补发。并发数与每秒请求数是两件事。
- 多数已接入接口的单项页写 4096 × 4096、50 MB。翻译限 6000 × 6000、10 MB。脚本只接收单帧 JPEG、PNG、WebP，按十进制字节限额，超过 10 MB 的照片先放到复核队列。保留原件，大图有必要时另做方向正确的工作副本。不要为抠图单价主动降低细节。
- 大多数结果链接约 1 小时可用，成功即下载。先正常解析 JSON，双重转义的 `\u0026` 才再还原成 `&`。不要丢掉签名参数，下载端不携带密钥。未知下载主机留任务 ID 核对，不降低证书要求或重建任务。

## 算粒与现金

所有收费任务都先报价，等用户明确确认本次操作和金额。每张无描边普通抠图扣 0.5 算粒。人民币参考成本按 1,000 算粒 79 元计，每张折合 0.0395 元，显示约 ¥0.04。多张用总算粒乘以 0.079，精确相乘后再四舍五入到分。不同套餐和赠送算粒的实际取得成本可能不同。

`pricing.additional_cash_cny` 使用余额与本批消耗的差额。余额足够时是 0，未知时不填写。缺口在 50 万算粒以内时，按[官网永久包](https://picwish.cn/api-pricing)列出的九档价格计算覆盖缺口的低价组合，假设可以多次购买和叠加。`single_pack` 列出能单独覆盖缺口的一档。更大缺口需要单独询价。价格快照不含促销、试用赠送、包月自动续费或商务折扣。仅提供估算，不会下单或划款。

将总行数扣掉重复、缓存、直接合格和本地处理的张数，得到仍需云处理的独立图数 N。D 张预先直接做智能切边，R 张抠图后才补做切边。在两者互不重复、每项只成功一次时，预算为 `0.5N + 2.5D + 3R`。精修、翻译和其它服务另计。只从算粒看，某类图若先抠再切的返工率高于 5/6，直接切边更省。质量、人工修边时间和补证成本可以让实际决策提前改变。

[官方定价](https://picwish.cn/api-pricing)有永久包和月包。按覆盖缺口的实际付款额做比较。不要把大包的平均单价当成本次现金支出。先用到期前可用的余额做测算，考虑后续月份能否用完，购买另需用户授权。
