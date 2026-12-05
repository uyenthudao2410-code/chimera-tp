# CHIMERA-TP Evolution — Báo cáo sẵn sàng triển khai, 05/12/2026

**Kết luận: mã trong workspace đã qua bộ kiểm thử tích hợp; chưa đủ điều kiện đưa lên live.** Phiên này thực hiện tuần tự bốn lát cắt, không mở thêm worker. Sao lưu, di trú Akashic, checkpoint và khôi phục chỉ chạy trên fixture. Hai daemon chỉ được quan sát qua các giao diện đã công bố; phiên này không build wheel, stage release, deploy, restart, sửa DB live, xóa staging, commit hay push.

> [!IMPORTANT]
> Hai node cuối phiên báo cùng nhãn Wave 7A, nhưng chưa đối chiếu hash bản chạy. Peak working set Windows được daemon báo là **166.59 MiB**, vượt trần **80 MiB**; `svhome` vẫn trên mục tiêu **55 MiB**. Hai beacon HTTP `200` không thay thế được cổng bộ nhớ hay soak.

Nguồn chính: [biên nhận live đã lược bỏ đường dẫn và nội dung nhạy cảm](file:///E:/DEV/chimera-tp/tasks/evolution_audit_dryrun_20261205.json), [log hồi quy cuối](file:///C:/Users/Admin/.gemini/antigravity/brain/43b3fa4c-9c75-4b4f-ada2-7b25936b551d/.system_generated/tasks/task-553.log).

## 1. Lịch sử và trạng thái thật

[Kiểm kê Git lúc bắt đầu](file:///C:/Users/Admin/.gemini/antigravity/brain/43b3fa4c-9c75-4b4f-ada2-7b25936b551d/.system_generated/steps/13/output.txt) ghi 77 commit từ 25/11 đến 05/12, đầu nhánh `7690ae503818`. Dự án đi từ transport nhiều lane/FEC, qua hardening workstation và bộ nhớ, đến Omega-Spine, Genesis v29, AXIOM và TALA. [Frontier 02/12](file:///E:/DEV/chimera-tp/docs/reports/CHIMERA_FRONTIER_EVALUATION_2026-12-02.md), [AXIOM RC2 03/12](file:///E:/DEV/chimera-tp/docs/reports/CHIMERA_AXIOM_ZERO_RC2_PROMOTION_2026-12-03.md) và [TALA 03/12](file:///E:/DEV/chimera-tp/docs/reports/CHIMERA_TALA_2026-12-03.md) là các mốc có chứng từ. Bề rộng tính năng đã tăng nhanh hơn bằng chứng vận hành: lịch sử soak kiểm kê **0/23 đạt** (17 thất bại, 4 còn ghi đang chạy, 2 thiếu trạng thái); [lượt TALA](file:///E:/DEV/chimera-tp/tasks/live_daemon_soak_tala_full_20261203.json) dừng ở `13,440.015 s` do PID/mốc khởi động `svhome` đổi. Triage SQLite cũ ghi **53 DB trên 23 root**, khoảng **3,995 MiB** staging theo kích thước logic, không phải dung lượng có thể thu hồi.

### Ba mốc riêng biệt, ngày 05/12 (UTC+07:00)

| Mốc | `win-desktop` | `svhome` qua PHANTOM | Diễn giải |
|---|---|---|---|
| [18:01, baseline Wave 6](file:///C:/Users/Admin/.gemini/antigravity/brain/43b3fa4c-9c75-4b4f-ada2-7b25936b551d/.system_generated/steps/23/output.txt) | `wave6_echo_patch_antispill_20261205`, PID `34592`; ~24 MiB hiện tại, peak **84.57 MiB** | Cùng nhãn Wave 6, PID `3126604`; ~61.5 MiB RSS, peak `66.06 MiB` | Evidence verified **4/22** và **1/20**. Lúc này Windows đã vượt trần peak. |
| 19:17, quan sát lại sau đổi PID | HTTP `200`, `wave7a_dedup_jsonguard_2049_20261205`, PID `24380`, khởi động `18:52:16` | HTTP `200`, vẫn Wave 6, PID `3164881`, khởi động `19:15:04` | Lệch nhãn thật tại mốc này; beacon verified **3/22** và **4/20**. Không can thiệp hai daemon. |
| [19:28:25, biên nhận live](file:///E:/DEV/chimera-tp/tasks/evolution_audit_dryrun_20261205.json#L1-L125) | HTTP `200`, Wave 7A, PID `24380`; `26.223 MiB` working set, **166.59 MiB peak** | HTTP `200`, Wave 7A, PID mới `3169572`; `57.988 MiB` RSS, `58.855 MiB` peak | Đã cùng nhãn báo cáo, **chưa chứng minh byte parity**. Không quy đỉnh bộ nhớ cho một thay đổi cụ thể: khác bản, PID và cửa sổ tải. |

- Biên nhận ghi `observed_at=2026-12-05T12:28:25.389323+00:00`, package `18.0.0` trên cả hai node. CLI thoát `0`, `ok=true`, `dry_run=true`, `live_observation=true`. Bộ xác minh ban đầu thoát `1` vì còn ghim PID/nhãn `svhome` của mốc 19:17. Đã giữ nguyên biên nhận, đọc đối chiếu lại và ghi nhận đổi PID/nhãn ngoài phạm vi phiên này; không chạy lại CLI để che drift.
- CLI chỉ GET beacon và `/v1/egress/stats` trên hai địa chỉ loopback đã công bố. Cả hai egress stats HTTP `200`; ghi nhận `22` và `1` request, đều là CONNECT, cache hit `0`. CONNECT mờ không kiểm thử cache L7. Cả hai trả nhóm `l7_cooperative` nhưng các bộ đếm đều `0`; sự hiện diện của trường gợi ý bản Wave 7A chạy có phần tương thích với cây làm việc chung, **không** xác nhận thành phần build hay cho thấy fetch, cache hit, cứu tuyến hoặc offload đã hoạt động.
- Beacon thấy Genesis protocol `29`, `loaded=true`. Không gọi `/v1/genesis/status`: [snapshot gọi `tick()`](file:///E:/DEV/chimera-tp/chimera_tp/platform/genesis/evolution.py#L321-L351), có thể kết thúc canary quá hạn và ghi `auth.set_many()`. Chứng từ giữ `status_queried=false`; số peer, tuyến và proposal live để `null`.
- MCP Windows lúc `19:29:59`: JSON-RPC `tools/list` trên `http://127.0.0.1:9780/mcp` trả HTTP `200`; verifier thoát `0`, đúng sáu tên: `chimera_bootstrap`, `chimera_xray_batch`, `chimera_surgical_bundle`, `chimera_atomic_patch`, `chimera_commit_verify`, `chimera_hive_cortex`. Kiểm tra danh mục, không gọi công cụ sửa mã trên daemon qua phép thử này.

## 2. Kiểm toán dữ liệu chỉ đọc

- **Akashic:** `integrity=ok`; `1,255` capsule, `1,197` khóa capsule cần chuẩn hóa, `17` bản ghi dư theo phép gộp. `184` antibody, `106` được phân loại low-signal, `84` là ứng viên cách ly theo quy tắc dry-run. Windows từng tách khóa theo kiểu viết ổ đĩa/UNC; các mẫu progress pytest, dòng caret hoặc mẩu docstring có thể tạo hit nhiễu. Hit không phải bằng chứng một biện pháp sửa có hiệu quả. Các số trên là dự kiến, không phải ghi/xóa đã thực hiện.
- **Quan sát file, không phải chứng minh từng byte:** trước/sau CLI (`19:28:25` → `19:28:29`), main `1,216,512 B` / `1796473224591010300 ns`, WAL `4,157,112 B` / `1796473704684218900 ns`, SHM `32,768 B` / `1796471537378792100 ns`; cả ba không đổi về hiện diện, size và `mtime_ns`. Không băm file live. Mốc post-MCP `19:29:59` giữ nguyên size của cả ba, nhưng `mtime_ns` của WAL thành `1796473798622583200`; không quy nguyên nhân từ hai lần stat và không coi writer đã dừng. Hai lượt tích hợp dùng override DB scratch, không dùng các file này làm fixture.
- **REM/trajectory:** `485` bản ghi báo verified từ `13` repo được gắn tag băm, `484` action thuộc nhóm `other`, `1` là `superposition_patch`; không có pattern đủ điều kiện để tạo proposal. `state=shadow`, `cu_used=0.0` trên giới hạn `5.0`, `cloud_dispatched=false`, `auto_activated=false`. Có dữ liệu đa repo và lịch sử có bản ghi tổng hợp; chưa có bằng chứng học hoặc cải thiện policy. Hệ thống cũng không dùng `0` mẫu làm bằng chứng một cartridge có thể tắt.
- **SQLite:** quét giới hạn dưới thư mục Chimera cục bộ phát hiện `19` DB, `81,534,976 B` database và `453,232 B` WAL, `14` WAL-mode và `5` rollback-mode; `db_scan.truncated=true` tại `30,000` mục. Đây là kết quả của phần cây đã duyệt, không phải tổng số trên host hay phép đối chiếu trực tiếp với triage cũ. Không chỉ định staging root cho lần quét này; `staging_bytes=0` không kết luận không có staging.

## 3. Kiểm kê thay đổi của phiên

| Lát cắt | Tệp của phiên | Phạm vi |
|---|---|---|
| 1 — Akashic / Synapse | [akashic_cortex.py](file:///E:/DEV/chimera-tp/chimera_tp/omega_spine/akashic_cortex.py), [synapse_unifier.py](file:///E:/DEV/chimera-tp/chimera_tp/platform/synapse_unifier.py), [test_akashic_detox_synapse.py](file:///E:/DEV/chimera-tp/tests/test_akashic_detox_synapse.py) | Chuẩn hóa drive/UNC có đường tra cứu legacy; ưu tiên cùng repo chỉ sau match thật; audit theo phạm vi; di trú giao dịch offline. Inventory SQLite/WAL, checkpoint có guard, CRC-16 và ABI `NXLR`/`ENDO`. Không hợp nhất DB vật lý. |
| 2 — Triad / Egress | [wire.py](file:///E:/DEV/chimera-tp/chimera_tp/platform/genesis/wire.py), [peers.py](file:///E:/DEV/chimera-tp/chimera_tp/platform/genesis/peers.py), [service.py](file:///E:/DEV/chimera-tp/chimera_tp/platform/genesis/service.py), [evolution.py](file:///E:/DEV/chimera-tp/chimera_tp/platform/genesis/evolution.py), [triad_planner.py](file:///E:/DEV/chimera-tp/chimera_tp/platform/genesis/triad_planner.py), [egress_membrane.py](file:///E:/DEV/chimera-tp/chimera_tp/platform/egress_membrane.py), [test_triad_phantom_and_l7_egress.py](file:///E:/DEV/chimera-tp/tests/test_triad_phantom_and_l7_egress.py) | Tuyến PHANTOM ring-1 dựa trên pin đã ký, chỉ fallback khi lỗi transport, không hạ HTTPS; lựa chọn placement chỉ tư vấn. GET/HEAD có ETag/304, cache/Singleflight cho request đủ điều kiện, cooldown 429, DLP và kiểm target/kết nối; không đi theo redirect, không đổi CONNECT hiện hữu. |
| 3 — REM / Probe | [rem_dreamer.py](file:///E:/DEV/chimera-tp/chimera_tp/platform/rem_dreamer.py), [agent_probe.py](file:///E:/DEV/chimera-tp/chimera_tp/platform/agent_probe.py), [test_rem_dreamer_and_causal_delta.py](file:///E:/DEV/chimera-tp/tests/test_rem_dreamer_and_causal_delta.py) | Phân nhóm evidence/RSS; JSONL giới hạn, tag repo băm, tối đa 3 gợi ý read-batch Shadow. SQLite authorizer chỉ đọc; delta giữ line ending, kiểm SHA và giới hạn path/kích thước/chi phí. Không sửa `_op_http_get`. |
| 4 — Adapters / CLI | [streamable_mcp.py](file:///E:/DEV/chimera-tp/chimera_tp/omega_spine/streamable_mcp.py) **(tệp chung, chỉ các hunk adapter)**, [substrate.py](file:///E:/DEV/chimera-tp/chimera_tp/platform/substrate.py), [chimera_evolution_audit.py](file:///E:/DEV/chimera-tp/scripts/chimera_evolution_audit.py), [test_evolution_wiring_invariants.py](file:///E:/DEV/chimera-tp/tests/test_evolution_wiring_invariants.py) | Ghép alias SQL/delta theo repo, Hive audit không khởi tạo cortex, không thêm tool eager hay delegate `http_get`. Các route operator chặn vhost/forwarding trước lookup/dial; resolver yêu cầu listener PHANTOM có trạng thái thật. CLI có dry-run và chế độ offline cần xác nhận rõ. Không sửa dashboard. |
| Tài liệu và chứng từ | [AGENTS.md](file:///E:/DEV/chimera-tp/AGENTS.md), [ROADMAP.md](file:///E:/DEV/chimera-tp/docs/ROADMAP.md), [evolution_audit_dryrun_20261205.json](file:///E:/DEV/chimera-tp/tasks/evolution_audit_dryrun_20261205.json), [báo cáo này](file:///E:/DEV/chimera-tp/docs/reports/CHIMERA_EVOLUTION_DEPLOY_2026-12-05.md) | Hướng dẫn vận hành, lộ trình và bằng chứng phân biệt fixture/live. |

**Thay đổi Wave 7A đồng thời, không thuộc phiên này:** [csharp_xray.py](file:///E:/DEV/chimera-tp/chimera_tp/omega_spine/csharp_xray.py), [hook_router.py](file:///E:/DEV/chimera-tp/chimera_tp/omega_spine/hook_router.py), [SKILL.md](file:///E:/DEV/chimera-tp/plugins/chimera-cortex/skills/chimera-omega-spine/SKILL.md), [test_wave7a_read_dedup_json_digest_and_ram.py](file:///E:/DEV/chimera-tp/tests/test_wave7a_read_dedup_json_digest_and_ram.py) và diff MCP khoảng `523` dòng đã có trước khi ghép adapter. Không revert hay stage phần đó. Diff thuần cho phiên này chưa tách khỏi tệp MCP chung.

## 4. Bằng chứng kiểm thử và lệnh đã chạy

Các dòng pytest dưới đây có tiền tố `python -m pytest`. Lượt tích hợp cuối dùng `CHIMERA_AKASHIC_DB` mới dưới scratch. Những lượt ban đầu không thống nhất override này; không dùng chúng để kết luận file live bất biến.

| Đối tượng | Tham số pytest | Exit | Kết quả |
|---|---|---:|---|
| Lát 1 | `-q tests/test_akashic_detox_synapse.py` | `0` | 13 passed |
| Akashic / PhoeniX hồi quy | `-q tests/test_omega_spine_csharp_akashic.py tests/test_mitosis_cpu_oracle_20261204.py tests/test_chimera_phoenix_reincarnation.py` | `0` | 32 passed, 7 subtests passed |
| Guard / Genesis trước lát 2 | `-q tests/test_exocortex_mnemosyne_guard.py tests/test_genesis_protocol.py tests/test_genesis_evolution.py tests/test_peer_egress_scope.py` | `0` | 12 passed, 18 skipped, 8 subtests passed |
| Lát 2 | `-q tests/test_triad_phantom_and_l7_egress.py tests/test_genesis_protocol.py tests/test_genesis_evolution.py tests/test_peer_egress_scope.py` | `0` | 38 passed, 18 skipped, 8 subtests passed |
| [Streaming / cooldown](file:///C:/Users/Admin/.gemini/antigravity/brain/43b3fa4c-9c75-4b4f-ada2-7b25936b551d/.system_generated/tasks/task-257.log) | `-q tests/test_egress_download_streaming.py tests/test_quota_cliff_defense.py` | `0` | 16 passed |
| [Lát 3](file:///C:/Users/Admin/.gemini/antigravity/brain/43b3fa4c-9c75-4b4f-ada2-7b25936b551d/.system_generated/tasks/task-385.log) | `-q -rs tests/test_rem_dreamer_and_causal_delta.py tests/test_agent_hyper_bus.py` | `2` → `1` → `0` | Lỗi import lúc collection, rồi 27 passed/1 failed/1 skipped vì fixture SQLite giả định sai cách `printf` trả `NULL`; lượt cuối 28 passed, 1 skip quyền symlink Windows |
| [Tích hợp lần đầu](file:///C:/Users/Admin/.gemini/antigravity/brain/43b3fa4c-9c75-4b4f-ada2-7b25936b551d/.system_generated/tasks/task-536.log) | Lệnh 11 tệp bên dưới | `1` | 1 failed, 149 passed, 19 skipped, 15 subtests passed (`37.21 s`) |
| [Tích hợp sau vá](file:///C:/Users/Admin/.gemini/antigravity/brain/43b3fa4c-9c75-4b4f-ada2-7b25936b551d/.system_generated/tasks/task-553.log) | Cùng lệnh 11 tệp, DB scratch mới | `0` | **150 passed, 19 skipped, 15 subtests passed** (`33.67 s`) |

```powershell
python -m pytest -q tests/test_akashic_detox_synapse.py tests/test_triad_phantom_and_l7_egress.py tests/test_rem_dreamer_and_causal_delta.py tests/test_evolution_wiring_invariants.py tests/test_wave6_atomic_patch_and_8kb_antispill.py tests/test_tala_frontier.py tests/test_agent_hyper_bus.py tests/test_omega_spine_csharp_akashic.py tests/test_genesis_protocol.py tests/test_genesis_evolution.py tests/test_peer_egress_scope.py
```

- Test virtual-host bắt `UnboundLocalError` tại `handle_host_proxy`: hai `import urllib.*` phía sau khiến `urllib` thành biến cục bộ chưa được gán tại nhánh từ chối sớm. [Bản vá](file:///E:/DEV/chimera-tp/chimera_tp/platform/substrate.py#L4621-L4637) dùng import riêng `urlsplit` (`causal_seq=644`); suite chạy lại xanh, kiểm tra 403 xảy ra trước lookup/dial. Các skip có điều kiện gồm extra Genesis, guard Linux đã provision và quyền symlink Windows; không tính như đã pass.
- Auto-verify của patch lát 1 từng timeout `124` ở `60 s`; patch đã áp dụng, không rollback. Lượt pytest có phạm vi ở trên là bằng chứng thực thi, không tính timeout là pass.
- [Fixture CLI](file:///E:/DEV/chimera-tp/tests/test_evolution_wiring_invariants.py) xác nhận dry-run exit `0` không đổi byte DB/WAL khi có sidecar; WAL đóng thiếu sidecar exit `1`, không tạo sidecar; tổ hợp apply/output sai exit `2`. Offline apply có xác nhận trên fixture WAL đóng exit `0`: backup `quick_check`, bằng toàn bộ hàng trước apply; di trú/cách ly, checkpoint, post-check `ok`; phục hồi snapshot bằng byte của **backup** và phục hồi qua SQLite Backup API bằng các hàng logic trước apply. Không yêu cầu pager header/WAL gốc giống bản backup. MCP aliases, giữ nguyên DB fixture, không khởi tạo cortex, PHANTOM listener, DLP/allowlist và response cap đều kiểm bằng fixture, không gửi upstream live.
- Kiểm tra fresh-process standalone **exit `0`**, `INVARIANTS_OK 6`; test companion kiểm cả tên sáu tool. Không thấy bốn module lazy trong `sys.modules` tại thời điểm import.

```powershell
python -c "import sys; import chimera_tp.platform.substrate, chimera_tp.omega_spine.streamable_mcp as m; assert len(m.EAGER_SUPER_TOOLS)==6; bad=[x for x in ('chimera_tp.platform.rem_dreamer','chimera_tp.platform.synapse_unifier','chimera_tp.platform.genesis.triad_planner','chimera_tp.platform.frontier') if x in sys.modules]; assert not bad, bad; print('INVARIANTS_OK', len(m.EAGER_SUPER_TOOLS))"
python scripts/chimera_evolution_audit.py --live --dry-run --json-out tasks/evolution_audit_dryrun_20261205.json
```

Lệnh audit live thoát `0`; verifier ghim baseline thoát `1` như mục 1; `tools/list` và stat hậu kiểm thoát `0`. `git diff --check` và `git status --short` sau audit đều thoát `0`; Git có cảnh báo chuyển newline, không báo lỗi whitespace. **Build wheel: không chạy, không có mã thoát.** Không dùng kết quả import để suy ra RSS lúc boot, snapshot idle thay soak, hay fixture ký tuyến để suy ra RTT/offload thật.

## 5. Cổng triển khai và hướng tiến hóa

1. **Tách diff và provenance.** Cổng commit đang bị chặn vì MCP trộn hunk Wave 7A. Tách commit sạch, build từ nguồn đã chốt, rồi mới stage hai node dưới ủy quyền. Đối chiếu hash wheel và cây runtime trên từng node; không dùng nhãn release thay hash.
2. **Điều tra bộ nhớ trước khi mở rộng.** Đo cold boot → idle → tải tái lập, lấy peak theo PID và ghi mốc nạp cartridge; so A/B với cùng workload. Ưu tiên tái hiện `166.59 MiB` ở Windows; tách private commit khỏi RSS/working set. Giữ Windows CPU/Turbo/IPC/AutoCAD ngoài đường tranh tài nguyên; áp fuse `svhome` 15 W. Không tự offload khi thiếu bằng chứng.
3. **Bảo trì Akashic ngoại tuyến.** Chỉ khi writer đã dừng và runtime kế tiếp đọc được khóa mới: xác minh backup rồi mới cân nhắc apply/checkpoint; kiểm thử restore độc lập trước khi đưa writer trở lại. Lặp lại thống kê nhiễu/merge theo repo, kiểm tra false-positive, không xóa theo số hit. Flag xác nhận của CLI là lời xác nhận của operator, không thay việc xác minh daemon đã dừng.
4. **Soak 24 giờ thật.** Chốt PID/start và nguồn build, giám sát peak Windows `< 80 MiB`, `svhome` hướng `< 55 MiB` với trần `< 80 MiB` và fuse điện năng; tách tải L7 khỏi CONNECT. Cần phép đo RTT, hiệu quả cache/coalescing và guard sống trước khi cân nhắc bất kỳ promotion nào. Chỉ cân nhắc dọn staging sau khi có số byte có thể thu hồi, bản phục hồi, và phép riêng; push cũng cần ủy quyền.
5. **Ý tưởng đáng thử sau khi qua các cổng:** để CHIMERA tiến hóa bằng **bằng chứng có thể phát lại**, không bằng thêm cartridge. Mỗi đề xuất REM mang hash nguồn, biến thể đối chứng, ngân sách RSS/điện và điều kiện dừng; chạy Shadow trên holdout, ghi quyết định có thể truy nguyên rồi chờ operator. Nếu chứng từ không đủ, giữ nguyên policy. Rust hóa, DB vật lý hợp nhất, CRDT/rollback phân tán và huấn luyện cloud chưa nằm trong thay đổi này.

### Kiểm tra cổng commit lúc 19:32:51 +07:00

| Lệnh | Exit | Quan sát |
|---|---:|---|
| `git rev-parse --short HEAD` | `0` | `7690ae5`, không đổi so với đầu phiên |
| `git status --short` | `0` | Thay đổi còn trong working tree, gồm báo cáo và biên nhận mới; các tệp Wave 7A đồng thời vẫn hiện diện |
| `git diff --cached --stat` | `0` | Rỗng; không có gì được stage |
| `git diff --stat -- chimera_tp/omega_spine/streamable_mcp.py` | `0` | `566` dòng thêm, `2` dòng xóa **gộp cả hai phạm vi**, không phải kích thước riêng của lát 4 |

**Quyết định:** giữ nguyên working tree và index; không `git commit`, không push.

## 6. Phụ lục hậu kiểm Wave 7A — Windows RAM (<80 MiB) và hook (<5.0 ms)

**Ứng viên cục bộ qua cả hai cổng offline; không phải kết quả của release đang chạy.** Hậu kiểm chạy trên daemon dùng cổng và dữ liệu cô lập, không ép trim working set, không restart hay deploy.

### Thay đổi có hồi quy

- [Bộ quét Rust](file:///E:/DEV/chimera-tp/native/chimera_core/src/xray_core.rs) không còn nạp nguyên tệp lớn vào RAM của từng worker. Tệp trên `512 KiB` dùng khối `64 KiB` và vùng chồng theo truy vấn; chỉ ghi Bloom khi đọc hết tệp. Bộ kiểm thử giữ thứ tự, số dòng, nội dung, CR/LF/CRLF, UTF-8 và nhánh fallback.
- [Ghost](file:///E:/DEV/chimera-tp/chimera_tp/platform/prometheus.py) mặc định `4 MiB` ở engine (`CHIMERA_GHOST_RING_MAX_BYTES` để cấu hình); quan sát đĩa không đổi được dùng lại, không đọc/nén/commit lần nữa. Không xem bytes do caller truyền là quan sát đĩa.
- [Hook](file:///E:/DEV/chimera-tp/chimera_tp/omega_spine/hook_router.py) tái sử dụng path/stat và snapshot nhỏ đã xác minh trong một sự kiện; [MCP](file:///E:/DEV/chimera-tp/chimera_tp/omega_spine/streamable_mcp.py) dùng lại đường dẫn canonical nội bộ. Giữ confinement/symlink check và bằng chứng read-dedup. Trailer trên store rỗng không khởi tạo Stigmergy; co-edit vẫn tạo store và sinh trailer. [Test hồi quy mới](file:///E:/DEV/chimera-tp/tests/test_windows_peak_ram_and_hook_latency.py) kiểm tra đường native thật, Bloom qua mép khối, Ghost, confinement và năm speculative hit.

### Kết quả đo offline trên Windows

| Phép đo | Trước | Ứng viên |
|---|---:|---:|
| AutoCAD, đỉnh working set toàn workload | `166.59 MiB` | **`74.88 MiB`** |
| AutoCAD, đỉnh working set trước → sau regex | `61.70` → `166.59 MiB` | `61.75` → `61.75 MiB` |
| AutoCAD, đỉnh private commit toàn workload | `155.15 MiB` | `63.70 MiB` |
| Ghost sau 30 lượt đọc | `7,932,740 B` | `3,921,289 B` trên trần `4,194,304 B`, `8` lần eviction |
| Bộ tái lập Windows đa kho ban đầu, đỉnh working set / private commit | Không đo lại bản trước | **`68.64` / `57.20 MiB`** |
| Speculative `post_tool_use`, thời gian server | Test đỏ `5.145 ms`; mẫu probe `3.775–7.219 ms` | **`1.798, 1.410, 1.457, 1.884, 1.579 ms`**; gate cũ qua `3/3` lần |

Hai lượt AutoCAD cùng đường dẫn, truy vấn và năm tệp C# lớn nhất; kiểm kê C# thô đổi `5,706 → 5,816` tệp, không phải snapshot giống từng byte. Ứng viên trả `40` hit, `files_scanned=410`. Không đồng nhất chỉ số working set, private commit hay thời gian HTTP end-to-end với nhau. Biên nhận: [AutoCAD](file:///C:/Users/Admin/.gemini/antigravity/brain/43b3fa4c-9c75-4b4f-ada2-7b25936b551d/scratch/wave7a-autocad-peak.candidate.json), [đa kho](file:///C:/Users/Admin/.gemini/antigravity/brain/43b3fa4c-9c75-4b4f-ada2-7b25936b551d/scratch/wave7a-original-peak.candidate.json).

### Build và kiểm thử đã chạy

| Kiểm tra | Exit | Kết quả |
|---|---:|---|
| `cargo build --manifest-path native/chimera_core/Cargo.toml --lib --release` | `0` | `16.92 s`; Python nạp DLL từ workspace, phép kiểm hash/loader exit `0` |
| `python verify_fast_chimera.py` | `0` | `1,531/1,531` parity, `4/4` A/A `FASTER`, kill-switch và MCP smoke pass; [biên nhận](file:///C:/Users/Admin/.gemini/antigravity/brain/43b3fa4c-9c75-4b4f-ada2-7b25936b551d/scratch/verify_fast_chimera_report.candidate.json) |
| `python repro_win_peak_rss.py` và wrapper so ngưỡng; `python repro_autocad_peak_ram.py` | `0`, `0` | Hai tiến trình không instrument, đỉnh working set dưới `80 MiB` |
| Pytest Wave 7A, 7 tệp | `0` | `58 passed, 1 skipped` (`33.09 s`); skip tạo symlink trên Windows; [log](file:///C:/Users/Admin/.gemini/antigravity/brain/43b3fa4c-9c75-4b4f-ada2-7b25936b551d/.system_generated/tasks/task-847.log) |
| Pytest lấy 5 mẫu speculative hit | `0` | `1 passed, 11 deselected` (`2.22 s`), từng mẫu dưới `5.0 ms` |
| `python -m pytest -q tests/test_exocortex_hooks_wire.py`, 3 lần liên tiếp | `0/0/0` | `8 passed` mỗi lần (`10.47/9.92/10.56 s`), không đổi assertion; [log](file:///C:/Users/Admin/.gemini/antigravity/brain/43b3fa4c-9c75-4b4f-ada2-7b25936b551d/.system_generated/tasks/task-854.log) |
| Pytest Evolution, 11 tệp | `0` | `150 passed, 19 skipped, 15 subtests passed` (`37.98 s`); [log](file:///C:/Users/Admin/.gemini/antigravity/brain/43b3fa4c-9c75-4b4f-ada2-7b25936b551d/.system_generated/tasks/task-863.log) |
| Import substrate và MCP trong tiến trình mới | `0` | `INVARIANTS_OK 6`; đúng sáu eager tool, không nạp `rem_dreamer`, `synapse_unifier`, `genesis.triad_planner` hay `frontier` |

DLL ứng viên SHA-256: `e3558ad789e376f370f306f1b22eb6213d48b54e63b57673c0ba51224cf79267`. Bản DLL workspace trước đó đã được sao lưu; không ghi vào thư mục release. Lần đầu suite 7 tệp exit `1` (`56 passed, 1 skipped, 1 failed, 2 errors`): ID pytest vượt giới hạn biến môi trường Windows và fixture hook thiếu memory để sinh whisper. Sửa hai fixture, không sửa ngưỡng kiểm thử. Các lệnh dùng Akashic cô lập và `TQUOTA_ADMIN_URL=http://127.0.0.1:1`:

```text
python -m pytest -q tests/test_wave7a_read_dedup_json_digest_and_ram.py tests/test_windows_peak_ram_and_hook_latency.py tests/test_exocortex_hooks_wire.py tests/test_omega_spine_native_hook.py tests/test_chimera_prometheus.py tests/test_work_efficiently_defense.py tests/test_bios_immune_ganglia.py
python -m pytest -q -s -k test_speculative_hook_five_under_5ms_and_lazy_stigmergy tests/test_windows_peak_ram_and_hook_latency.py
python -m pytest -q tests/test_exocortex_hooks_wire.py
python -m pytest -q tests/test_akashic_detox_synapse.py tests/test_triad_phantom_and_l7_egress.py tests/test_rem_dreamer_and_causal_delta.py tests/test_evolution_wiring_invariants.py tests/test_wave6_atomic_patch_and_8kb_antispill.py tests/test_tala_frontier.py tests/test_agent_hyper_bus.py tests/test_omega_spine_csharp_akashic.py tests/test_genesis_protocol.py tests/test_genesis_evolution.py tests/test_peer_egress_scope.py
```

**Chưa triển khai.** Lần quan sát live Windows gần nhất của phiên: PID `24380`, bản `wave7a_dedup_jsonguard_2049_20261205`, đỉnh lịch sử `166.59 MiB`. Không thay biên nhận live trước đó. **Wave 7B vẫn HOLD**: oracle niêm phong không qua (`3/4` mutation); không chạy lại thí nghiệm tính quota hoặc sửa oracle/audit. Các bước cần ủy quyền riêng: build và triển khai release Windows, rebuild `.so` Linux cho `svhome`, đối chiếu hash và đo lại RAM/hook trên daemon đã triển khai, soak thật `24 h`, rồi mới cân nhắc push. Không dùng kết quả offline để công bố live PASS.
