# Synthetic Fixtures for Phase 1 Walking Skeleton

All records in `synthetic_events.jsonl` and `synthetic_person_ir.json` depict a purely fictional persona (**陈默 / Chen Mo**, `slug="chen-mo"`, `sender_id="wxid_chenmo"`). No real user data is present.

The fixture exercises:
- Multi-group nickname unification (`"Mo"` in `AI 工程交流群`, `"大陈"` in `周末骑行与咖啡群`, `"陈默"` in direct chat and moments, all sharing `sender_id="wxid_chenmo"`).
- Group-chat noise filtering (`"[动画表情]"`, `"哈哈哈"` dropped; `"收到"` preserved when referenced by `reply_to_id`).
- Group-chat context windowing and out-of-window `reply_to_id` parent pull-in (`G1#1005` replying to `G1#1001` 45 minutes earlier).
- Cross-source contrasts (`group_chat` vs `direct_chat` vs `moments`).
