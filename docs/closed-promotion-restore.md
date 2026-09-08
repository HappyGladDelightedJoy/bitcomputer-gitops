# 미병합 EMR 배포 PR의 태그 복원

자동 생성된 EMR 배포 PR을 **Merge 없이 Close**하면 `automation/emr-prod-images` 브랜치의 `envs/prod/values.yaml`에서 이미지 태그만 최신 GitOps main 값으로 복원한다. 예를 들어 main이 A, 제안이 B라면 브랜치에 B → A 복원 커밋을 추가한다. main이 그 사이 C로 바뀌었다면 C를 사용한다.

GitOps main과 EKS의 배포 상태는 변경하지 않는다. ECR 이미지도 삭제하지 않는다. PR 브랜치의 태그 이외 값, 파일과 주석을 보존하며, force push나 PR 생성·재개·병합을 하지 않는다. 이 기능은 운영 배포의 롤백이 아니다.

## 실행 위치와 권한

- `.github/workflows/restore-closed-promotion.yml`이 GitOps 저장소의 `pull_request_target: closed`를 받는다. `merged == false`, 같은 저장소, main 대상, 지정된 자동 배포 브랜치 조건을 모두 확인한다.
- 해당 이벤트의 신뢰한 기본 브랜치 커밋(`github.sha`)에서만 스크립트를 checkout한다. PR 코드를 실행하지 않는다.
- GitOps 기본 `GITHUB_TOKEN`의 Contents 쓰기와 Pull requests 읽기를 사용한다. 추가 PAT, AWS 자격 또는 EMR 저장소 쓰기 권한은 필요하지 않다. 조직/저장소 정책에서 해당 토큰 권한이 허용돼 있어야 한다.
- 테스트는 일반 PR과 main push에서 외부 쓰기 없이 실행한다. Close 복원은 이 workflow와 helper가 기본 브랜치에 반영된 이후 발생하는 이벤트부터 동작한다. GitHub 실행 대기에 따라 시작 시간이 달라질 수 있다.

## 거절 기록과 동시 변경

복원 커밋에는 EMR 자동 PR의 v1 형식인 `EMR-Prod-Promotion: v1`, `EMR-Proposal`, `EMR-Source`를 보존한다. PR 본문에 있는 원래 제안 기록도 유지한다. **태그는 main 값으로 복원하되, 거절한 EMR 커밋은 그대로 기억**하므로 기존 EMR 파이프라인이 동일/이전 실행을 재제안하지 않는다.

8개 이미지의 9개 필드만 처리한다. prescription-api와 certificate-api는 같은 태그여야 하고, seeder는 `seed.data.image.tag`를 사용한다. 경로는 EMR의 `.github/ci/gitops_promote.py` v1 제안 형식과 맞춰야 한다. 수동 PR 등 이 식별 기록이 없는 PR에는 적용하지 않는다.

차트 기본값과 prod values에 있는 `apps`·`seed` 아래 `image` 객체가 등록 목록과 정확히 일치하는지 검사한다. 새로운 이미지 경로가 생기면 생성·복원 목록도 함께 수정해야 하며, 목록에 없는 태그를 조용히 건너뛰지 않는다. ArangoDB·플랫폼 이미지와 DR 값은 이 EMR 앱 태그 자동화 대상에 포함하지 않는다. 기존 앱 이미지를 재사용하는 xray 시드와 squid-loader는 해당 앱 태그를 따라간다.

| 상황 | 동작 |
| --- | --- |
| Merge로 닫힘 / PR을 다시 열었음 | 복원 생략 |
| 같은 브랜치에 다른 제안 ID 또는 새 열린 PR이 있음 | 새 제안을 보존하고 이전 복원 생략 |
| 예전 Close 이후 다시 열고 닫힌 PR | `closed_at`이 다르면 예전 이벤트 생략 |
| 브랜치가 이미 삭제됨 | 다시 만들지 않고 종료 |
| 태그가 이미 main과 같음 | 추가 커밋 없이 종료 |
| 동일 제안의 마지막 커밋이 PR 본문보다 최신 | 그 커밋의 거절 기준도 복원 커밋에 보존 |
| 마지막 커밋이 사람이 작성한 커밋이거나 YAML/공유 태그가 불일치 | 자동 복원을 중단하고 오류 표시 |
| 처리 중 main·브랜치·PR이 변경됨 | 갱신 전 재확인 후 중단; ref는 fast-forward만 허용 |

두 저장소의 Actions concurrency는 서로 공유되지 않으므로 제안 ID와 실제 ref/PR 상태를 함께 확인한다. PR 상태 확인과 ref 갱신은 GitHub에서 하나의 원자적 작업이 아니다. 갱신 직후에도 종료 상태를 확인하며, 그 짧은 구간에 PR이 재개되는 등 상태가 바뀌면 복원 커밋이 이미 반영됐을 수 있다는 오류를 표시한다. 현재 브랜치와 PR을 확인하고 **실패한 복원 작업만 재실행**한다. PR이 재개되거나 새 제안이 시작됐으면 재실행은 복원을 생략한다.

## 실패한 복원 재처리

첫 Close 처리에서 복원 잡이 실패하거나 시간 초과되면 `gitops-job-recovery.yml`이 기본 브랜치의 코드로 실행된다. 기본 `GITHUB_TOKEN`의 **Actions 쓰기, Contents 읽기**로 해당 복원 잡만 최대 2회 추가 재실행한다. 원래 Close 이벤트와 원래 코드가 사용되며, 복원 스크립트는 현재 PR 상태·제안 ID·main 태그를 다시 읽는다. 그 사이 재개·병합·새 제안·브랜치 삭제가 발생했으면 기존 생략 조건이 그대로 적용된다.

재실행 완료 이벤트(`run_attempt > 1`)는 새 재처리 worker를 만들지 않는다. worker는 직접 완료를 기다리며 전체 대기 시간은 20분이다. 반복 실패·권한 문제·수동 변경은 오류로 남기고 사람이 원인을 해결한 뒤 **복원 잡만** 다시 실행한다. 사람이 취소한 실행은 자동 재시작하지 않는다. 이 기능은 무제한 재시도나 GitHub 이벤트 미전달·삭제된 실행까지 보장하는 방식이 아니다.

[GitHub의 30일 재실행 기한·최대 50회 제한](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs)과 최신 시도의 잡 ID를 확인한다. 재처리에는 ECR 게시나 운영 배포 권한이 없으며 PR을 만들거나 Merge하지 않는다. workflow와 helper가 GitOps 기본 브랜치에 반영된 뒤에 활성화된다.

## 로컬 검증

```bash
python -m pip install PyYAML==6.0.2
python -m unittest discover -s .github/ci -p 'test_*.py' -v
actionlint -ignore '^unexpected key "queue" for "concurrency" section\.' .github/workflows/restore-closed-promotion.yml .github/workflows/gitops-job-recovery.yml
```

actionlint 1.7.12는 GitHub의 `queue: max`를 아직 인식하지 않아 해당 진단만 제외한다. 실제 GitHub 검사는 이후 PR을 요청하고 올렸을 때 확인한다. 이 구현을 작성하는 동안 운영 저장소·PR·AWS는 수정하지 않는다.
