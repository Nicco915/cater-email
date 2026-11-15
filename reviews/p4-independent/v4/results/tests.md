# Test execution evidence (V4-00)

Candidate imports: `/Users/nz/orca/workspaces/cater/cater-ai-p4/src/cater/app/application.py`; Python 3.13.5 pytest 9.1.1.

- Targeted selected files: exit 0, **47 passed**; no failed/errors.
- Application suite: exit 0, **714 passed / 7 skipped** (this includes `test_config.py`; excluding config it is 700/7).
- `tests/app/test_config.py`: exit 0, **14 passed**.

## Skipped tests and reasons

- SKIPPED [1] ../../../../../../../../../Users/nz/orca/workspaces/cater/cater-ai-p4/tests/app/test_core_e2e.py:51: real parts sample or templates not available
- SKIPPED [1] ../../../../../../../../../Users/nz/orca/workspaces/cater/cater-ai-p4/tests/app/test_mail.py:67: sample .msg not present
- SKIPPED [1] ../../../../../../../../../Users/nz/orca/workspaces/cater/cater-ai-p4/tests/app/test_mail.py:101: sample .msg not present
- SKIPPED [1] ../../../../../../../../../Users/nz/orca/workspaces/cater/cater-ai-p4/tests/app/test_scripts.py:96: pwsh is not installed
- SKIPPED [1] ../../../../../../../../../Users/nz/orca/workspaces/cater/cater-ai-p4/tests/app/test_scripts.py:115: pwsh is not installed
- SKIPPED [1] ../../../../../../../../../Users/nz/orca/workspaces/cater/cater-ai-p4/tests/app/test_scripts.py:129: pwsh is not installed
- SKIPPED [1] ../../../../../../../../../Users/nz/orca/workspaces/cater/cater-ai-p4/tests/app/test_stage3_acceptance.py:1192: 真实研究邮件不足三封（gitignored 本地材料），跳过只读回放

Counts are recorded observations, not a hardcoded safety threshold; no failure is hidden. Full core/commercial fixture regression was not rerun (coordinator/main-only).
