# 电商美工操作手册

从本技能目录运行，输入和输出优先用绝对路径。所有路径按参数传递，文件名中的引号和符号不得拼成可执行代码。

## 首次配置

```sh
python3 -B scripts/ecommerce.py setup
python3 -B scripts/ecommerce.py doctor
python3 -B scripts/ecommerce.py auth --gui
python3 -B scripts/ecommerce.py doctor --verify
```

- `setup` 检查 Node.js、npm 与 sharp，必要时按锁文件安装本机依赖；两者都会自动检查围巾/毛巾模式并返回 `scarf_mode.ready`、缺失包和修复指引，无需额外口令。`doctor` 只检查。加 `--skip-key-check` 可跳过凭据检查，不能据此声称已绑定账户。首次装依赖需要访问 npm，图片不会上传。
- 只有需要首次绑定时才用 `auth --gui`。它先向佐糖查余额，再写入系统凭据库，最后回读确认。用户决定换号才加 `--replace`。已有宿主秘密变量 `PICWISH_API_KEY` 时优先使用它，在原宿主更新。`doctor --verify` 仅查询余额。不要显示密钥、签名地址或完整服务端返回。
- macOS 用钥匙串，Windows 用凭据管理器，Linux 桌面用 Secret Service 与 `secret-tool`，弹窗还需 `zenity`。无 GUI 可在交互终端执行 `auth` 隐藏输入，或让宿主管理秘密变量。`auth --stdin` 只接可信秘密管道，禁止把密钥放在命令行、重定向文本或普通聊天里。
- 运行目录默认是用户数据目录下的 `ecommerce-artwork`，macOS 在 `~/Library/Application Support`，Windows 在 `%LOCALAPPDATA%`，Linux 在 `$XDG_DATA_HOME` 或 `~/.local/share`。托管技能可复用宿主分配的运行目录。设置 `ECOMMERCE_ARTWORK_HOME` 可指定独立的绝对路径。不要放入公开仓库、交付目录或多人共享盘。

## 报价、确认和交付

单张与批量遵守相同流程。选择下列与需求对应的命令。`quote` 默认离线。计划收费时加 `--with-balance`，只查询可用余额，不上传图片。若全是本地任务，则不查账户。

```sh
python3 -B scripts/ecommerce.py quote --input "/path/to/photo.jpg" --with-balance
python3 -B scripts/ecommerce.py quote --desktop "黑杯" --with-balance
python3 -B scripts/ecommerce.py quote --desktop-folder "新品" --with-balance
```

把张数、范围、拟用接口、单价、预计总算粒和 `pricing.summary` 发给用户，等待本次明确确认。比如“新品 60 张，重复 10 张，可本地处理 10 张。其余 40 张交给佐糖普通抠图，每张 0.5 算粒，预计 20 算粒，折合 ¥1.58。余额足够，需另付 ¥0.00。确认后执行。”

- `pricing.reference_cost_cny` 按公开永久包折算，`pricing.additional_cash_cny` 是考虑余额后估计的新增现金。两者不要相加。后者为空时不能报零。无凭据、余额不足、查询失败或有待核账的任务时不发可用确认码。
- 有足额余额时 `expect` 是本次报价的一次性确认码，由 Agent 保管。它不能代替用户确认。收到确认后使用原始清单，把原值传入 `$EXPECT`，用户确认的算粒上限传入 `$CAP`。`--confirmed` 表示已取得用户对该笔报价的同意。不得把后续收费默认算进来。
- 报价绑定账户、计划、输入、报价依据和金额。提交前再次校验余额，同一确认码只能用于一次收费执行。即使上次未扣成功，也先复核已有回执，再为剩余工作重新报价。
- 只改尺寸、复用底稿等零算粒任务可直接使用 `--max-credits 0`。即使用户给过长期预算，也不能跳过新收费的逐次报价。

```sh
python3 -B scripts/ecommerce.py cutout --desktop "黑杯" --expect "$EXPECT" --max-credits "$CAP" --confirmed
python3 -B scripts/ecommerce.py cutout --desktop-folder "新品" --expect "$EXPECT" --max-credits "$CAP" --confirmed
python3 -B scripts/ecommerce.py cutout --input "/path/to/master.png" --max-credits 0 --sizes 1600 --jpg
```

| 输入或选项 | 含义 |
| --- | --- |
| `--input` | 一个或多个指定文件。支持单帧 JPEG、PNG、WebP |
| `--desktop` | 桌面单张图片名，可以省略唯一匹配的扩展名。没有准确匹配时根据 `choices` 澄清 |
| `--folder`、`--desktop-folder` | 选一个具体的商品目录。`--recursive` 才包含子目录，跳过隐藏项、链接和识别出的历史结果目录 |
| `--person` | 用户明确需要人像时才选。物品默认 `object` |
| `--scarf` | 强制围巾/毛巾主体分离与缝制标签去字；依赖或识别不可用就停止，不静默出图 |
| `--scarf-mask` | 仅配合单图 `--scarf` 使用已人工核对的同尺寸配件移除蒙版 |
| `--no-scarf-auto` | 关闭围巾/毛巾自动路由，维持普通物品流程 |
| `--max-credits 0` | 只接受无需新上传的任务。有新收费项就停在报价，不会自动拆单 |
| `--out`、`--sizes`、`--jpg` | 新建输出目录，不能在批量输入目录内。尺寸如 `1088,1600`，最多 8 个，范围 256 到 4096。`--jpg` 在 PNG 外补白底 JPG |
| `--angle` | 只用于一张已目测的图，单位为度，正值顺时针。只改变本地排版 |
| `--work` | 专用的任务与回执目录。报价、提交、恢复和重用须保持同一目录。默认是运行目录里的 `workspace` |

原图有方向或常见隐私元数据时尽量转为校正过的 PNG 工作副本。含敏感内容的图片仍须在上传前自行确认。简易入口对需要上传的图片按最长边 4096 像素、10 MB 保守检查。无法读取、纯色空图、极少透明点或不明确的透明度会被列入检查。`by_kind.white-check` 仅表示四周接近白色，需另看内部和主体细节。若原片已符合要求，先从收费清单排除或使用可用的透明底稿。

**看懂报价**　`items` 是纳入计划的行数，`excluded` 是排除数，`unique_jobs` 是去重后的任务数。`phases.local` 表示本地处理，`saved` 表示已下载，`new` 表示需要新提交。相同内容和操作只创建一次任务，重复文件在清单里保留各自的对应关系。`new_credits` 只计算新任务。输入、处理方式或缓存变化都可能改变确认码，需要重新核对。

**看懂结果**　`results.first.white`、`alpha`、`master` 分别指首张白底、透明图和原尺寸透明稿。`results.directory` 为输出目录。`results.framed` 是已排版的独立图数。批量每 25 张出一页预览。`charged` 为本次核对后的算粒，`null` 表示不能确定。若多人共用同一 API 账户，同时扣费可能导致差额无法核对。预算检查使用已知单价，无法替服务方锁定单价。

## 围巾 / 毛巾本地模式

```sh
python3 -B scripts/ecommerce.py cutout --input "/path/to/scarf.png" --scarf --max-credits 0 --out "/path/to/new-output"
python3 -B scripts/ecommerce.py cutout --input "/path/to/scarf.jpg" --scarf --scarf-mask "/path/to/reviewed-mask.png" --max-credits 0 --out "/path/to/another-output"
python3 -B scripts/scarf.py --doctor --work "/path/to/private-workspace"
```

- 仅 macOS 提供自动分类和 OCR。像素处理依赖 Pillow、NumPy、SciPy，编译系统 Vision 封装需要 Swift；`setup` 和 `doctor` 自动返回 `scarf_mode.pixel_ready` 与 `vision_ready`。`ready=false` 时读取 `next`；`missing_packages` 非空则先取得用户同意，再执行 `install_command` 并重新 `setup` 复检。缺依赖不会影响普通抠图，明确 `--scarf` 时会停止并说明原因。
- 白底图通过色差分离主体，透明底稿沿用有效 alpha。普通照片若需线上抠图，仍先走普通 `cutout` 的报价与确认；本地后处理本身不联网、不扣算粒。
- 分离的配件和外挂吊牌整体移除；缝制标签只去文字。与主体接触的配件、相近大小的多个主体和未分离眼镜会触发复核。`--scarf-mask` 必须是用户已经核对的同尺寸灰度蒙版，白色区域表示要移除的配件，不能拿它批量套用。
- OCR 使用 320 像素图块、280 步长、4 倍放大和 0/90/180/270 四个方向。合并图虽能减少调用，但实测会漏小字，因此不采用。识别结果按图块内容、清理后的 alpha 和 Swift 脚本哈希缓存，成品底稿还校验算法版本与输出 SHA256；重复导出不会重新识别。
- `label_text.ocr_sheets` 是本次使用的识别页数，不代表联网次数或算粒。`status=ready_for_review` 仍需人工看图；`needs_review` 不会生成自动成品。

## 中断后怎样避免重复扣点

1. 先看 JSON。`needs_authorization` 要核对授权范围和报价，`key_configured=false` 要配置账号。`not_submitted` 表示没有开始新的创建请求。`partial` 说明有未处理项。`ready_for_review` 表示文件已生成，仍需目检。
2. 出现 `billing_hold` 或 `unsettled_plan`，使用它给出的原计划号。其他中断用原任务 `plan`，不要用 `expect`。保持同一个账号和工作目录，执行 `python3 -B scripts/ecommerce.py resume --plan "$PLAN"`。这条命令只查询、取回和核对已发任务，不会新建收费任务。
3. `counts.saved` 是已下载数量，`remaining_new` 是还没提交的数量。结算恢复后重新报价，已保存项目会命中缓存。全部已保存时用 `cutout` 和原输入、`--max-credits 0` 重新排版。若结果目录已创建，选新的目录。
4. 创建超时且没有任务号、计费偏差、账号不符、签名过期或明确失败时保留 `workspace` 下的任务和原始回执。按提供方后台核对时间、任务、实际扣费与可恢复结果。不要删回执、换工作目录或自动重发。未查清时报告未解决项。
5. 退出码 0 表示命令执行完毕，仍需看 `verified` 或状态字段。1 表示部分失败、有待核项或费用未清，2 表示输入或环境错误，3 表示缺少授权、凭据或需恢复。任何非零返回先读本次结果。

## 进阶操作

一般用 `ecommerce.py`。特定需求和成本有授权时才用 `artwork.py` 选择[其他接口](picwish.md)。该入口按原文件提交，须先自行检查方向、元数据、尺寸和蒙版。`--work` 使用与简易入口相同的私有 workspace 路径，避免丢失已有回执。

```sh
python3 -B scripts/artwork.py estimate --total 4000 --skipped 800
python3 -B scripts/artwork.py plan --work "$WORK" --input "$PHOTO" --route correct --with-balance
python3 -B scripts/artwork.py status --work "$WORK" --plan "$PLAN"
python3 -B scripts/artwork.py run --work "$WORK" --plan "$PLAN" --max-credits "$CAP" --expect "$EXPECT" --confirmed
python3 -B scripts/artwork.py render --work "$WORK" --plan "$PLAN" --out "$OUT" --sizes 1088,1600 --proof --contact
```

`plan --with-balance` 在本机准备计划并只读查余额，`status` 查看本地回执。先展示报价，等用户明确接受后才能运行 `run`。每次补做或改用其他接口都要为新增的费用重报。`render` 只对合适的透明底稿排版，其余结果按接口单独检查。`plan --csv` 接受表头 `source,route,sku,slot,mask`，文件路径相对 CSV。`run` 和 `resume` 支持 `--workers 1` 到 `4`，默认 1，第一张先单独结算。并发时一组里已发出的请求仍可能完成。

## 离线回归

```sh
python3 -B scripts/ecommerce.py setup --skip-key-check
python3 -B -S -m unittest discover -s tests -v
```

测试使用合成图和模拟服务，不读取真实密钥，不验证线上扣费或第三方服务效果。
