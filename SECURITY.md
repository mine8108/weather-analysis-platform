# 安全说明（Security）

独立工作台与保留的 Streamlit 入口共用 Supabase。本文说明安全模型与告知事项。

## 负责任披露
发现安全漏洞请联系仓库维护者（GitHub: mine8108）或私信 Issues。请勿公开细节直至修复完成。

## 密钥管理规范
- 所有敏感凭证（SUPABASE_URL、SUPABASE_ANON_KEY、SUPABASE_SERVICE_ROLE_KEY、ADMIN_PASSWORD、DEEPSEEK_API_KEY、OPENAI_API_KEY）仅存放于服务端环境变量、Streamlit Cloud Secrets 或本地 `.streamlit/secrets.toml`（已被 `.gitignore` 屏蔽）。
- 禁止在源码中硬编码任何密钥。
- `.streamlit/secrets.toml.example` 仅为占位模板，不含真实值。
- 读图使用独立的 `DEEPSEEK_API_KEY` 和 `OPENAI_API_KEY`。服务端只向所选模型的服务商发送图片及说明。不得将密钥发送至浏览器、写入任务日志或报告。旧版 Streamlit 入口还支持在受保护的本地 `.env.local` 中存放密钥。
- 缺少所选模型密钥时禁用生成。调用失败不自动换模型或重发。两家服务商的调用均由部署方付费，读图配额适用于两种模型。

## Supabase 行级安全（RLS）
RLS 策略定义于 `sql/schema.sql`，需在 Supabase 控制台 SQL Editor 执行该文件（可重复执行）：
- `datasets`：策略 `datasets_owner_only`，`using (auth.uid() = user_id)`，用户仅访问自己的数据。写入一律经 `save_dataset`（SECURITY DEFINER）在服务端强制存储配额，客户端无直插/直改权限。
- `profiles`：仅本人可 select；update 权限已从 authenticated 撤销，配额列只能由 service_role（管理员面板）修改。
- `vision_usage` 仅本人可读。登录用户可调用 `get_vision_quota` 与 `begin_vision_call`，均取当前认证身份。调用账本 `vision_calls` 仅由服务端和专用函数处理，`settle_vision_call` 限 service_role 结算。旧的 `record_vision_usage` 已对客户端及 service_role 撤权。
- `invite_codes`：启用 RLS 且不开任何 anon / authenticated policy，仅经 SECURITY DEFINER 函数访问。码为 128 bit 随机值，库中只存 SHA-256 摘要；默认 7 天过期，`revoked_at` 由管理员一键作废，验码/认领/核销三条路径都过滤过期与作废。
- `gfs_cache`：读只经 `get_gfs_cache(key)` RPC，按精确 key 返回一行，客户端对表没有 select 权限，因此无法枚举他人查询过的坐标；写与删除只经 `put_gfs_cache`，且该函数仅授予 `service_role`。应用服务端用 service_role 客户端写入，登录用户不能直接调用，因此无法伪造缓存。函数内仍校验 key 与经纬度自洽、数据形状与单行 100KB 上限，写入时刷新 `updated_at` 并清理 6 小时前的旧行。客户端对表的 select/insert/update/delete 权限已收回。
- `admin_audit_log`：管理员操作审计表，RLS 开启且对 anon/authenticated 无任何策略与表权限，只允许 service_role 写入；记录生成/作废邀请码、调整存储配额与读图配额。
- `security_selfcheck()`：仅 service_role 可调，返回 `schema_version`、各表 RLS 状态、public 函数对 anon/authenticated/service_role 的执行权、以及业务表的表级读写权限。管理员面板每次解锁先跑一次，自检不通过即停止管理操作。
- 关键列 CHECK：角色、配额非负、缓存经纬度/天数/模型/单行大小、读图计数非负、邀请码有效期，均由数据库约束兜底。
- 函数执行权：Supabase 的默认权限会把 anon/authenticated 直接授予新函数，只 `revoke ... FROM public` 收不干净。`schema.sql` 因此对每个函数显式收回 anon/authenticated，再按需授予。

## 独立站和权限复核（2026-12-12）

- 业务表权限、序列权限、RLS 与函数授权共同限制访问。匿名角色对 9 张表零授权，登录用户只获四项表权限。客户端不可调用缓存 RPC、邀请码 RPC、结算或自检。全表操作不依赖 RLS 拦截。自检同时检查 17 个函数的签名数、固定搜索路径、策略表达式和角色。
- 六个登录用户可调用的 SECURITY DEFINER 函数见 `modules/supabase_backend.py` 的 USER_FUNCTIONS。数据库检查身份与归属，保留当前客户端接口。新增函数后需重新核对默认授权。密码泄露检查是 Auth 服务设置，SQL 不会开启它。
- 独立部署通过 HttpOnly、SameSite=Strict 的随机会话 Cookie 识别浏览器。Streamlit Community Cloud 过滤请求 Cookie，挂载版改为在标签页内存中持有随机会话标识，只通过同源 HTTPS POST 的请求体传递。切勿记录请求体。标识不进入 URL、浏览器持久存储、静态资源或下载内容。登录和解锁轮换标识，退出或空闲一小时失效。刷新标签页需重新登录。外部入口要求 HTTPS、精确配置的来源、受信代理与单进程部署。离线预览仅本机可用。后台任务记录和密钥目录禁止以静态资源形式提供。参见[独立工作台部署与回退](docs/独立工作台部署与回退.md)。

## 已落实的安全核查（2026-07-26）
- git 历史扫描：从未提交真实 `.streamlit/secrets.toml`，无密钥泄露。
- 仓库内 `docs/Supabase基本操作说明.docx` 仅含占位符说明（`https://xxxx.supabase.co`），无真实 URL / key。
- RLS 策略经代码审阅确认正确。

## 2026-10-18 审计修复（代码侧）
- 邀请码验码 / 认领 / 核销 / 释放改为仅 `service_role` 可执行，注册流程由服务端代调；注册失败不再区分「邮箱已注册」。
- 新增出站请求配额（`outbound_usage` + `begin_outbound_call()`，默认每人每日 200 次），覆盖 GFS 预报、实况、空气质量、历史 API 与天气墙批量请求。
- `save_dataset` 改为先取 `profiles` 行锁、再统计配额与数量，修复并发 TOCTOU。
- 天气墙城市名 HTML 转义，城市结构统一归一化（控制字符、长度、坐标有限性/范围）；本地偏好文件按 uid 分区。
- 上传 CSV/Excel 增加行 / 列 / 单元格上限与解析缓存；读图像素上限收紧到 1600 万并剥离 EXIF/PNG 文本块。
- GFS 缓存读取收归 `service_role`，一级会话缓存加 1 小时 TTL；第三方错误文本不再回显给用户。
- 管理员失败计数按会话隔离 + 全局滑动窗口限速；调试输出需 Secrets 中 `DEBUG_MODE = true` 才生效。
- `search_path` 统一补 `pg_temp`，收回触发器函数与 `invite_codes` 表权限，`security_selfcheck` 判定改为「缺失即失败」。

注意：`st.markdown(unsafe_allow_html=True)` 在 1.59.1 走 rehype-raw，**不经过 DOMPurify**；任何数据字符串必须先 `html.escape`。DOMPurify 只对 `st.html` 生效。

**2026-10-18 线上核验**：Supabase「Allow new users to sign up」确认为关闭；「Confirm email」已开启；`sql/schema.sql` 已重跑成功；修复代码已推送并部署，管理员面板安全自检通过；邀请码注册端到端回归通过（测试账号已删除）。

**依赖供应链（SEC-04）**：`constraints.txt` 锁定传递依赖版本，CI 使用 `pip install -r requirements.txt -c constraints.txt`；`pip-audit` 已改为阻断式（审计整个已安装环境，含传递依赖），并新增每周 `security-audit` 工作流。哈希锁文件需联网用 `pip-compile --generate-hashes` 生成，目前尚未落地。

**数据库集成测试**：`integration_tests/` 提供三条需要真实 Supabase 的用例（并发存储配额、并发出站配额、邀请码函数执行权），默认跳过，只在独立 staging 项目运行；说明见 `integration_tests/README.md`。

上述历史版本的出站配额与邀请码功能依赖配套数据库迁移。完整变更与验证见 `research/audit-2026-10-18/修复记录.md`。

## 公开库部署须知
- 源码与 anon key 对所有人可见，保持最小授权并核对 RLS 和函数执行权。
- `service_role` key 仅存在于服务端，绝不进入前端或代码。
- 建议定期在 Supabase 后台轮换 anon / service_role key。
- Streamlit Cloud 位于美区，国内访问存在延迟；免费层有休眠、内存与并发限制。
- 任何人可 fork 本库直接部署，建议搭配 LICENSE（MIT）明确归属。

## Pillow 依赖漏洞：临时风险缓解（2026-12-28）

- CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9 涉及 Pillow 的 ImageMath 整数运算，可能造成进程异常退出。读图共用入口在两次打开图片时仅启用 PNG、JPEG、WebP 解码器；在完整性校验前检查像素数。运行时代码不使用 ImageMath，回归测试防止直接新增该用法。
- 这是应用侧风险缓解，不是对 Pillow 的漏洞修复，也不证明其所有依赖路径均不可触达。保留每周与 CI 的 pip-audit 阻断，不增加忽略项。
- 正式修复版发布后，同步更新 requirements.txt、requirements-web.txt、constraints.txt，并重新进行依赖审计、图片处理与接口回归。[上游公告](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9)
