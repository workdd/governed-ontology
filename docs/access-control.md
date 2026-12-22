**권한 관리 구조** governed-ontology 가 원본 DB 의 권한을 그래프 권한으로 옮기고, PostgreSQL 이 그 권한을 직접 강제하게 만드는 구조와 처리 순서를 설명합니다.

# 01. 전체 구조

권한은 원본 DB 에서 시작해 스펙 파일을 거쳐 그래프의 GRANT 와 RLS 정책이 됩니다. 스펙이 바뀌려면 제안, 승인, 인증을 거쳐야 하고, 적용 결과는 `audit` 가 실제로 조회해서 확인합니다.

```mermaid
flowchart LR
  src[("원본 DB<br>테이블 SELECT 권한")] -- "init: 권한 읽기" --> spec["스펙 파일<br>라벨별 readers, row_acl"]
  spec -- "ontology propose" --> gov[("ontology_version<br>review")]
  gov -- "approve (다른 역할)" --> cert["certified"]
  cert -- "apply" --> g[("AGE 그래프<br>GRANT + RLS 정책")]
  g -- "audit: 역할마다 실제 조회" --> chk{"스펙이 허용한<br>범위와 같은가"}
  src -. "grants: 원본 권한이 바뀌었는지" .-> spec
```

- 권한을 판단하는 주체는 PostgreSQL 입니다. 애플리케이션이나 프롬프트가 거르지 않으므로, 어떤 클라이언트로 접속해도 같은 결과가 나옵니다.
- 판단 근거는 역할 멤버십(`pg_has_role`)뿐입니다. 사용자가 바꿀 수 있는 세션 설정은 권한 판단에 쓰지 않습니다.

# 02. 권한의 출처: init

`init` 은 원본 스키마를 읽어 스펙 초안을 만듭니다. 권한과 관련된 것은 세 가지입니다.

| 원본 | 스펙 | 비고 |
| --- | --- | --- |
| 테이블에 대한 `SELECT` 권한을 가진 역할 (소유자 제외) | 그 라벨의 `readers` | 원본에서 읽을 수 있던 역할이 그래프에서도 그 라벨을 읽습니다. PUBLIC 에 준 권한은 옮기지 않고, `grants` 도 PUBLIC 권한의 변화는 확인하지 않습니다 |
| 일부 컬럼에만 `SELECT` 를 가진 역할 | 경고만 출력 | RLS 는 행을 숨기지 속성을 숨기지 않습니다. 그런 컬럼은 별도 라벨로 나눠야 합니다 |
| 없음 | `row_acl`, `vle_roles`, `approvers` | 사람이 직접 채웁니다 |

`row_acl` 은 행 단위 권한입니다. 예를 들어 `{column: region, role: "region_{value}"}` 이면 `region='north'` 인 행은 `region_north` 역할의 멤버만 봅니다. 그 컬럼이 NULL 인 행은 기본(`if_missing: deny`)으로 아무도 보지 못하고, `if_missing: readers` 이면 라벨의 readers 가 모두 봅니다.

`row_acl: {from: PASSAGE_NOTE}` 처럼 쓰면 행이 자기 컬럼 대신 부모 행의 권한을 상속합니다. RAG 청크가 원래 문서의 권한을 따르는 경우입니다. 각 passage 는 `PASSAGE_NOTE` 엣지로 연결된 note 가 받는 `_acl` 을 그대로 받고, 연결된 note 가 없으면 passage 자신의 `if_missing` 을 따릅니다. note 의 권한이 바뀌면 다음 load 에서 passage 도 새 버전이 생겨 `as_of` 로 과거 권한을 조회할 수 있습니다. `audit` 은 passage 에 저장된 `_acl` 이 아니라 note 의 컬럼으로 기대값을 계산합니다. 상속은 한 단계만 되고, 엣지는 passage 자신의 테이블에서 읽는 참조여야 합니다. 예제는 `demos/notes` 에 있습니다.

# 03. 변경 승인: propose, approve, apply

스펙은 파일을 고친다고 바로 적용되지 않습니다. `governed_ontology.ontology_version` 표에 버전으로 올라가고, 아래 규칙은 트리거가 DB 안에서 강제합니다.

```mermaid
stateDiagram-v2
  [*] --> review: ontology propose
  review --> certified: approve 가 min_approvals 에 도달
  certified --> applied: apply (가장 최신 certified 만, 한 번만)
  certified --> superseded: 더 새 버전이 certified 됨
```

| # | 규칙 | 어겼을 때 |
| --- | --- | --- |
| 1 | 제안자와 승인자는 `current_user` 로 기록되고 클라이언트가 값을 쓸 수 없습니다 | 다른 사람 이름으로 승인을 위조할 수 있습니다 |
| 2 | 승인자는 가장 최신 certified 스펙(certified 버전이 아직 없으면 제안된 스펙)의 `approvers` 역할에 승인 시점에 속해 있어야 하고, 제안자가 아니어야 합니다. 필요한 승인 수는 그 스펙과 제안된 스펙의 `min_approvals` 중 큰 값입니다 | 자기가 낸 변경을 자기가 승인하거나, 새 스펙에 승인자를 바꿔 넣어 스스로 승인 조건을 낮출 수 있습니다 |
| 3 | 새 버전 번호는 이전 모든 버전보다 커야 합니다 | 과거 버전을 다시 끼워 넣을 수 있습니다 |
| 4 | 가장 최신 certified 버전만, 한 번만 apply 할 수 있습니다 | 승인되지 않았거나 밀려난 스펙이 적용됩니다 |
| 5 | 이미 행이 있는 라벨은 이름을 유지한 채 다른 원본(스키마, 테이블), 키, 양끝을 가리키도록 바꿀 수 없습니다. 예전 버전에서 은퇴한 라벨 이름을 다른 의미로 다시 쓰는 것도 같습니다. `ontology propose` 가 경고하고 `apply` 가 거부합니다. 새 관계에는 새 라벨 이름을 씁니다. `renamed_from` 으로 이름만 바꾸는 라벨도 옛 라벨과 같은 의미여야 합니다 | 옛 의미로 적재된 행이 새 의미로 보이고, 새 readers 에게도 보입니다 |

`apply` 는 그래프별 lock 을 잡고, 정책 SQL 실행과 적용 기록(`apply_log`)을 한 트랜잭션으로 커밋합니다.

# 04. apply 가 만드는 것

`policy.render` 가 스펙 하나로 SQL 전체를 만듭니다. `governed-ontology policy render spec.yaml` 로 적용하지 않고 SQL 만 볼 수 있습니다.

## 라벨 테이블

라벨마다 아래를 실행합니다.

1. 소유자를 뺀 모든 역할의 `SELECT` 를 회수합니다(PUBLIC 포함). 스펙에서 빠진 reader 는 여기서 권한을 잃습니다.
2. PUBLIC 의 `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE` 를 회수합니다.
3. 스펙의 `readers` 에게 `SELECT` 를 줍니다.
4. RLS 를 켜고 `governed_ontology_read` 정책을 다시 만듭니다.

정책 조건(`USING`)은 아래를 모두 만족해야 합니다.

| 조건 | 뜻 |
| --- | --- |
| `_acl` 이 없거나, 현재 역할이 `_acl` 역할의 멤버 | 행 단위 권한 |
| `_valid_from ≤ as_of < _valid_to` | 유효 시점 ([시점 적재 구조](load-and-time.md) 04절) |
| `known_at` 이 설정되면 그때까지 적재된 버전. 이때 `known_at` 이후에 닫힌 버전은 `as_of < _valid_to` 를 만족하지 않아도 열린 것으로 봅니다 | 적재 시점 |
| `_acl_now` 가 없거나, 현재 역할이 `_acl_now` 역할의 멤버 | 과거 버전에 적힌 최신 버전의 행 권한. 그 뒤 회수된 행을 과거에서도 숨김 |
| 테이블이 `blocked_then()` 목록에 없음 | 그 시점에 라벨 읽기 권한이 없던 역할에게 과거를 숨김 |
| 엣지 라벨이면: 시작 노드와 끝 노드가 모두 이 역할에게 보임 | 숨은 노드의 id 가 엣지의 `start_id`, `end_id` 로 새지 않게 함 |

## 부모 테이블

AGE 의 라벨 테이블은 `_ag_label_vertex`, `_ag_label_edge` 를 상속합니다. 라벨 없는 `MATCH (n)` 과 `MATCH ()-[e]->()` 는 부모 테이블을 읽는데, PostgreSQL 은 부모를 통해 읽을 때 자식 테이블의 정책을 적용하지 않습니다. 그래서 부모 테이블에도 정책을 겁니다.

```
_ag_label_vertex 정책:  has_table_privilege(tableoid, 'SELECT') AND 행 조건
_ag_label_edge   정책:  has_table_privilege(tableoid, 'SELECT') AND 행 조건 AND 양끝 노드 보임
```

`tableoid` 는 그 행이 실제로 들어 있는 자식 테이블입니다. 부모를 통해 읽어도 "그 라벨을 읽을 권한이 있는가"를 다시 확인하는 셈입니다.

## 가변 길이 경로와 그래프 통계

`[*1..3]` 같은 가변 길이 경로(`age_vle`)와 `vertex_stats`, `age_graph_stats` 는 AGE 의 전역 그래프 캐시를 읽습니다. 이 캐시는 RLS 를 거치지 않으므로, 행 조건으로는 막을 수 없습니다. 대신 함수 실행 권한을 회수합니다.

- `EXECUTE` 는 어느 그래프의 `vle_roles` 에 든 역할만 가집니다. 나머지는 PUBLIC 을 포함해 모두 회수합니다.
- 함수는 DB 전체에 하나뿐이라 그래프별로 나눌 수 없습니다. 그래서 그래프마다 신뢰하는 역할을 `governed_ontology.vle_grant` 표에 기록하고, 모든 그래프의 목록을 합쳐서 권한을 정합니다.
- `vle_roles` 의 역할은 그래프 전체의 구조를 볼 수 있는 신뢰 대상입니다. 경로가 보이지 않는 노드를 지나갈 수 있기 때문입니다.
- 한 그래프라도 어떤 역할을 `vle_roles` 에 넣으면, 그 역할은 DB 안의 모든 그래프에서 가변 길이 경로와 통계를 실행할 수 있습니다. 일반 라벨 조회는 그래프마다 RLS 가 그대로 거릅니다.
- `vle_roles` 가 아닌 역할은 어느 그래프에서도, `snapshot` 복사본에서도 가변 길이 경로를 실행할 수 없습니다. 복사본도 같은 정책을 쓰기 때문입니다. `snapshot` 은 신뢰 역할이 시점이 맞는 경로를 보게 하는 용도입니다(가변 길이 경로는 시점 필터를 거치지 않습니다).
- AGE master 는 [apache/age#2561](https://github.com/apache/age/pull/2561) 로 이 캐시에 RLS 를 적용했습니다. 이 수정이 들어간 릴리스는 아직 없습니다.

## 스펙에서 빠진 라벨

그래프에는 있는데 스펙에 없는 라벨은 은퇴(retire)시킵니다. 모든 `SELECT` 를 회수하고 정책을 `USING (false)` 로 바꿉니다. 행은 소유자와 이력을 위해 남고, 다음 적재가 열린 버전을 닫습니다.

## 정책 보조 함수

| 함수 | 역할 |
| --- | --- |
| `governed_ontology.member_of()` | 현재 역할이 속한 역할 목록. 쿼리마다 한 번만 계산합니다 |
| `governed_ontology.as_of()`, `known_at()` | 세션 설정에서 시점을 읽습니다 |
| `governed_ontology.blocked_then(그래프, 역할)` | 물어본 시점에 역할이 읽을 수 없던 라벨 테이블의 목록을 `reader_history` 에서 찾습니다 |
| `governed_ontology.prop()` | agtype 속성에서 값 하나를 꺼냅니다 |

- 보조 함수는 모두 `search_path` 를 고정합니다. 읽기 역할이 자기 스키마에 `pg_has_role` 같은 이름의 함수를 만들어 가로채지 못하게 하기 위해서입니다.
- 행 조건은 함수 호출이 아니라 정책 안에 펼쳐서 적습니다. 함수로 감싸면 행마다 약 170µs 가 들고, 펼치면 약 2µs 입니다.

# 05. 읽기 역할이 쿼리할 때

```mermaid
flowchart TD
  q["Cypher 쿼리"] --> l{"라벨 테이블에<br>SELECT 권한이 있는가"}
  l -- "없음" --> deny["permission denied"]
  l -- "있음" --> p{"부모 테이블을 거치는가<br>(라벨 없는 MATCH, 엣지 순회)"}
  p -- "예" --> pp["부모 정책: 그 행의 자식 테이블<br>SELECT 권한 다시 확인"]
  p -- "아니오" --> rc
  pp --> rc["행 조건: _acl, 유효 시점, 적재 시점, 그 시점과 현재의 권한"]
  rc --> e{"엣지인가"}
  e -- "예" --> ep["양끝 노드가 모두 보여야 통과"]
  e -- "아니오" --> ok["결과에 포함"]
  ep --> ok
  q --> v{"가변 길이 경로나 통계인가"}
  v -- "어느 그래프의 vle_roles 에도 없음" --> deny
  v -- "어느 그래프의 vle_roles 에 있음" --> all["캐시를 읽음: RLS, 시점 필터 없이 전체 구조"]
```

- 숨은 행은 에러 없이 결과에서 빠집니다. 라벨 자체에 권한이 없을 때만 에러가 납니다.
- 정책 조건이 읽기 역할의 WHERE 조건보다 먼저 평가됩니다. 그래서 숨은 행의 값을 0으로 나누는 식의 에러를 일으켜 값을 알아내는 방법도 막힙니다.

# 06. 권한 확인: audit 와 grants

| 명령 | 비교 대상 | 동작 |
| --- | --- | --- |
| `audit` | 스펙이 허용하는 범위와 실제 조회 결과 | 스펙의 readers 마다 그 역할로 전환해 라벨별, 라벨 없는 노드, 엣지, 가변 길이 경로, 그래프 통계를 조회합니다. 기대값은 SQL 정책이 아니라 Python 이 원본 행과 스펙으로 따로 계산합니다. 정책이 틀려도 자기 실수를 숨기지 못하게 하기 위해서입니다. `row_acl` 컬럼을 속성으로 남기지 않은 라벨의 행은 따로 계산할 근거가 없어 비교에서 빠지고 `unverifiable` 로만 표시됩니다 |
| `audit` (권한 없는 역할) | 아무것도 보이지 않아야 함 | PUBLIC 권한만 가진 임시 역할을 롤백되는 트랜잭션 안에서 만들어 같은 검사를 합니다. 스펙에 제한된 reader 가 하나도 없어도 기본 차단을 확인합니다 |
| `audit` (권한 드리프트) | DB 의 실제 GRANT 와 스펙 | 스펙에 없는 역할이 가진 `SELECT`, `EXECUTE` 를 보고합니다 |
| `grants` | 원본 DB 의 현재 권한과 스펙 | 원본에서 권한이 바뀌었는데 스펙에 반영되지 않은 경우를 보고합니다 |

`audit` 는 누출이나 드리프트가 있으면 종료 코드 2를 돌려줍니다. CI 나 적재 뒤 확인 단계에 넣을 수 있습니다. 다만 아래 두 경우는 종료 코드 0으로 끝나도 검사가 된 것이 아니므로, 출력에서 따로 확인합니다.

- `skipped`: 감사 계정이 임시 역할을 만들 수 없거나 그 reader 역할로 전환할 수 없어 검사하지 못한 경우입니다. 요약 줄에 `N skipped` 로 나옵니다.
- `unverifiable`: 위 표의 `row_acl` 컬럼을 속성으로 남기지 않은 행입니다.

# 07. 권한 모델의 경계

| 대상 | 볼 수 있는 범위 | 이유 |
| --- | --- | --- |
| superuser, 라벨 테이블 소유자 | 모든 행, 모든 버전 (`as_of` 무시) | PostgreSQL 에서 소유자와 superuser 는 RLS 를 거치지 않습니다. 적재는 소유자로 하고 조회는 읽기 역할로 합니다 |
| `vle_roles` 의 역할 | 그래프 전체 구조 | 가변 길이 경로와 통계가 RLS 를 거치지 않습니다 |
| 읽기 역할 | 스펙이 허용한 행 | 위 05절 |
| 모든 역할 | 카탈로그 메타데이터: 대략의 행 수(`pg_class`), 라벨 이름, 정책 내용, 역할 이름 | PostgreSQL 이 모든 역할에 보여 주는 정보입니다. 숨겨야 하면 별도 데이터베이스로 나눕니다 |

`as_of` 와 `known_at` 은 보기 필터이지 보안 경계가 아닙니다. 누구나 바꿀 수 있고, 바꿔도 그 시점과 현재의 권한이 둘 다 허용하는 행만 보입니다. 자세한 위협 모델은 [security.md](security.md#threat-model) 에 있습니다.
