# 닫힌 자동 제안 브랜치의 태그 정리

이 기능은 **선택적인 브랜치 정리**다. EMR은 거절된 PR 뒤에 main 기준으로 새 제안을 만들므로, 이 기능을 설치하지 않아도 거절한 태그가 다음 PR에 섞이지 않는다. 두 저장소 PR의 병합 순서 의존성은 없다.

자동 배포 PR을 Merge 없이 닫으면 해당 브랜치의 이미지 태그를 **복원 처리 시점의 GitOps main 값**으로 맞춘다. 배포 중인 main, ECR 이미지와 클러스터는 변경하지 않는다.

## 남기는 구성

- `.github/workflows/restore-closed-promotion.yml`: 기본 브랜치 코드로 PR Close 이벤트를 확인하고 복원한다.
- `.github/ci/restore_closed_promotion.py`: 대상 PR·마커·상태를 확인한 뒤 등록된 9개 태그만 수정한다.
- `.github/ci/test_restore_closed_promotion.py`: 쓰기 범위, 사람의 변경, 재실행, 동시 변경을 검증한다.

EMR과 중복되던 `gitops_job_recovery.py`, 해당 테스트와 재처리 workflow는 제거했다. 자동 재시도 worker는 없다. 복원 실패는 원인을 확인한 뒤 해당 잡만 수동 재실행한다. EMR의 실패 복구와 별개로 동작한다.

## 실행 조건과 보존 범위

같은 GitOps 저장소의 main 대상 PR 중 `automation/emr-prod-images` 또는 `automation/emr-prod-images-<run_id>` 브랜치가 Merge 없이 닫힌 경우만 처리한다. 다른 저장소·브랜치·병합된 PR·열린 PR은 무시한다. 이벤트에 지정된 그 브랜치에만 쓴다.

`pull_request_target`이지만 head 코드를 체크아웃하거나 실행하지 않는다. 기본 브랜치 스크립트만 실행하며 Contents 쓰기·Pull requests 읽기 권한을 사용한다. PR 본문은 메타데이터로 파싱하고 셸에 넣지 않는다. ref는 `force: false`로만 갱신한다.

8개 이미지가 사용하는 9개 태그 경로를 검사한다. prescription/certificate 공유 태그와 seeder를 포함한다. 태그 외 설정·주석·다른 파일을 보존하고, 대상 태그 누락·등록되지 않은 image 경로는 실패 처리한다. 새 서비스는 EMR 생성 목록, 이 복원 목록, prod values와 차트 기본값을 함께 갱신한다.

| 상황 | 처리 |
| --- | --- |
| 같은 Close 이벤트 재실행 | 이미 main 태그면 noop |
| 브랜치 삭제됨 | branch-missing; 다시 만들지 않음 |
| 새 제안 ID 또는 같은 브랜치의 새 열린 PR | new-proposal; 변경하지 않음 |
| 자동 본문 블록 또는 자동 head 커밋 마커 없음 | human-owned; 사람의 브랜치 보존 |
| main·PR·브랜치가 읽은 뒤 변경됨 | 쓰기 중단; 확인 후 수동 재실행 |

사람이 자동 PR을 인수할 때는 **자동 본문 블록을 제거**한다. EMR의 `promotion-decisions.json`에도 handoff와 포함 실행들의 abandon을 기록해 다음 자동 제안을 재개한다. GitOps 기본 토큰은 EMR 결정 파일을 읽지 않으므로 인수 표시를 별도로 확인한다. 복원 커밋에는 원본 제안 ID와 마지막 EMR SHA를 보존해 오래된 실행이 거절한 제안을 다시 생성하지 않게 한다.

main·PR·ref 갱신은 원자적이지 않다. 두 차례 재확인과 fast-forward 제한을 적용하지만 마지막 읽기 직후 사람이 상태를 바꿀 가능성은 남는다. 오류 시 현재 PR/브랜치를 확인하고 사람의 변경을 강제 덮어쓰지 않는다.

## 검사와 운영 확인

테스트 workflow는 helper·테스트·관련 workflow가 바뀐 PR/push에서 실행한다. 일반 charts/values 변경은 기존 `chart.yml`의 lint 잡에서 이미지 등록 목록 검사 하나만 실행한다. 복원 전체 테스트를 별도 잡으로 중복 실행하지 않으면서 신규 이미지 누락도 확인한다. Close 이벤트는 모든 main 대상 PR에서 전달될 수 있어 관련 없는 PR의 skipped 실행 표시는 남는다.

```bash
python -m pip install PyYAML==6.0.2
python -m unittest discover -s .github/ci -p 'test_*.py' -v
actionlint -ignore '^unexpected key "queue" for "concurrency" section\.' .github/workflows/restore-closed-promotion.yml
```

actionlint 1.7.12가 지원하지 않는 concurrency.queue 진단만 제외한다. GitHub/ECR/클러스터에 쓰지 않는 로컬 테스트이며 실제 Close 이벤트와 권한 검증은 기본 브랜치 적용 후 별도 확인한다.
