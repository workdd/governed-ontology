# governed-ontology 와 NVIDIA Auto Ontology

[English](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.md) | **한국어** | [简体中文](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.zh-CN.md)

| | 비교한 버전 | 출처 |
| --- | --- | --- |
| governed-ontology | 0.10.0 (커밋 `5a221ad`), 비공개 데이터셋은 0.11.0, 0.13.0, 0.15.0, 0.16.0 도 | [github.com/workdd/governed-ontology](https://github.com/workdd/governed-ontology) |
| NVIDIA Auto Ontology | v1.4.0 (커밋 [`f6a2110`](https://github.com/NVIDIA/auto-ontology/tree/f6a21107b6da9522f470114262e692e54c0c796a), 2026-12-09) | [github.com/NVIDIA/auto-ontology](https://github.com/NVIDIA/auto-ontology) |

2026-12-21 에 governed-ontology 메인테이너가 썼습니다. 그 점을 감안해 읽어 주세요. 아래 주장은 모두 코드, 문서, 측정 결과에 링크했고, 직접 확인하지 못한 내용은 **미검증**으로 표시했습니다. 틀린 곳은 이슈로 알려 주세요.

## 한 줄 결론

두 도구는 맡는 범위가 다릅니다. **Auto Ontology 는 만들어 냅니다.** 여러 종류의 데이터베이스에서 시맨틱 레이어(용어, 설명, 조인, SQL 속성)를 생성하고, 자체 text-to-SQL 에이전트로 그 위에서 질문에 답합니다. **governed-ontology 는 통제합니다.** PostgreSQL 스키마로 만든 그래프에서 행마다 누가 읽을 수 있는지, 특정 날짜에 그래프가 어땠는지, 변경마다 제안자가 아닌 사람이 승인했는지를 PostgreSQL 이 강제합니다. 초안은 Auto Ontology 가 더 많이 만들고, 초안이 나온 뒤에 벌어지는 일은 governed-ontology 가 더 많이 통제합니다.

## 한눈에 보기

| | governed-ontology 0.10.0 | Auto Ontology v1.4.0 |
| --- | --- | --- |
| **목적** | 관계형 데이터를 권한이 걸린 그래프로 옮김. 에이전트가 조회하는 온톨로지 그래프에 접근 권한, 이력, 변경 승인을 붙임 | 기업 메타데이터로 온톨로지를 생성하고 그 위에서 분석 질문에 답함 (text-to-SQL) |
| **입력 원천** | PostgreSQL: 스키마 하나, 0.11.0 부터는 한 데이터베이스의 스키마 여러 개. 테이블, 키, `SELECT` 권한, 컬럼 주석 | 엔진 11종(PostgreSQL, MySQL, Databricks, Snowflake, ClickHouse, Trino, BigQuery, Kyuubi, HeavyDB, DuckDB, SQLite), 엔진이 제공하면 쿼리 이력, 저장된 SQL, Ossie YAML |
| **선언 안 된 관계 찾는 방법** | 명명 규칙(직접 쓰거나 Claude 가 스키마당 한 번 읽어 작성), 선택적으로 테이블별 LLM 제안이나 LLM 판정. 모든 후보는 고유값의 95% 이상이 대상의 기본 키나 유니크 키에 있어야 채택 | 테이블마다 LLM 이 외래 키 후보를 제안하고, 테이블을 가로질러 임베딩 검색과 LLM 선택으로 고른 뒤 고유값 비교와 실제 조인 결과로 확인 |
| **회차 간 재현성** | `--naming FILE` 과 `--no-llm-describe` 를 쓰면 `init` 이 LLM 을 부르지 않아 같은 스키마, 같은 데이터에서 같은 초안이 나옴. LLM 옵션을 쓰면 초안이 달라질 수 있음(BIRD dev 에서 백엔드 두 개가 68개와 69개). 적용된 그래프는 새 spec 버전이 승인될 때만 바뀜 | compile 대부분 단계에서 LLM 호출. 새로 돌리면 초안이 달라질 수 있고, 공개 데이터에서 얼마나 달라지는지는 **미검증**. compile 할 때마다 조인별 시맨틱 외래 키를 다시 고름 |
| **관계마다 남는 근거** | spec 에 방법, 값 포함 비율, 확인한 값 수, 판정 모델, 신뢰도, 이유. `diff` 가 승인자에게 `[INFERRED]` 로 표시 | v1.4.0 은 연결 자체만 저장(`column__semantic_fk`: 컬럼, 속성, `use_in_join_paths`). 어떻게 찾았는지 저장하자는 PR([#645](https://github.com/NVIDIA/auto-ontology/pull/645))은 머지되지 않고 닫힘 |
| **사람 검토, 승인** | spec 버전을 DB 에 저장. 제안, 제안자와 다른 역할의 승인, `min_approvals` 도달 시 인증, 적용 순서. 클라이언트가 아니라 트리거가 강제 | 전문가가 UI 나 API 로 용어, 설명, SQL 속성, 관계를 고치고 certified 로 표시. certified 는 검토했다는 표시이며 "에이전트의 검색 방식을 바꾸지 않음"([architecture.md](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/docs/architecture.md)) |
| **결과 저장소** | Apache AGE(Cypher), 일반 PostgreSQL 테이블(읽기 전용 SQL, 이웃, 경로), Neo4j Enterprise | PostgreSQL 테이블과 pgvector 임베딩. Ossie YAML 가져오기, 내보내기 |
| **접근 제어** | 라벨별, 행별(`row_acl`) PostgreSQL 행 수준 보안. 원본 권한에서 독자를 가져옴. 라벨 없는 매치와 엣지까지 막는 정책 생성. 역할별로 조회해 보는 `audit` | 앱 역할 `admin`, `viewer`([access.json](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/frontend/auth/access.json)), SSO, API 토큰, 연결별 스키마, 테이블 허용, 거부 목록. 원본 데이터를 사용자별로 행 단위 필터링한다는 내용은 문서에서 찾지 못함(코드는 **미검증**) |
| **시점 조회** | AGE 와 일반 PostgreSQL 에서 `as_of`(유효 시점), `known_at`(적재 시점). Neo4j 는 미지원 | 문서에 없음 |
| **에이전트(MCP)** | DB 사용자 하나로 로그인하는 MCP 서버(또는 bearer 토큰마다 역할 하나). 읽기 전용 Cypher, SQL, `as_of`, 용어, 지표. REST API 도 있음 | 공개 API 위의 읽기 전용 MCP 서버: 용어 조회, `check_answerable`, `ask_question`(답, SQL, 행). REST API, 웹 채팅 |
| **용어와 설명** | `init` 이 컬럼 주석과 LLM 으로 초안 작성, 스펙과 함께 승인, DB 가 역할별로 걸러 제공 | 스키마, 메타데이터, 쿼리 이력에서 모델이 초안 작성, 전문가가 인증([README](https://github.com/NVIDIA/auto-ontology/blob/cf26d76c1370243cc896fe012d3391282d2aa36a/README.md)) |
| **실행 형태** | 데이터베이스에 붙는 Python 패키지 하나. REST API 와 정기 적재용 컨테이너 이미지와 Helm 차트 | 웹 앱, 백엔드, 수집, MCP 서비스([README](https://github.com/NVIDIA/auto-ontology/blob/cf26d76c1370243cc896fe012d3391282d2aa36a/README.md)) |
| **라이선스** | Apache-2.0 | Apache-2.0 |
| **외부 LLM 의존** | 선택. 의미와 용어 초안은 지정한 OpenAI 호환 엔드포인트나 Claude(Anthropic SDK)로 만든다. 둘 다 없거나 `--no-llm-describe`, `--naming FILE` 이면 LLM 없이 동작. `--llm-samples` 를 주지 않으면 스키마만 나감 | compile 과 답변에 필수. 모델 역할 4개. 기본은 NVIDIA 엔드포인트, 자체 호스팅 NIM 을 포함한 OpenAI 호환 엔드포인트도 가능 |
| **운영 성숙도** | 알파. 기여자 1명. 컨테이너 이미지, Helm 차트, 읽기 전용 대시보드. CI 에서 PostgreSQL 16 + AGE 1.6.0, PostgreSQL 17 로 검증 | v1.4.0 까지 릴리스, Helm 차트, SSO, 웹 UI. 2026-12-21 기준 GitHub 기여자 41명 |

## governed-ontology 가 나은 점

- **접근을 DB 가 행 단위로 강제합니다.** MCP 로 붙은 에이전트는 어떤 형태의 Cypher 를 쓰든 자기 DB 역할이 읽을 수 있는 것만 받고, `audit` 이 역할마다 그래프를 승인된 spec 과 대조합니다([security.md](https://github.com/workdd/governed-ontology/blob/main/docs/security.md)). Auto Ontology 의 역할은 앱 안에서 무엇을 할 수 있는지를 정하며, 원본 행을 사용자별로 거르는 내용은 문서에 없습니다.
- **변경은 승인을 거치고, DB 가 그것을 강제합니다.** 다른 역할이 승인하기 전에는 spec 버전을 적용할 수 없고, 이것은 UI 관례가 아니라 트리거입니다. Auto Ontology 는 사람의 수정을 다음 compile 에도 유지하지만, 조인마다 쓸 시맨틱 외래 키는 compile 할 때마다 다시 고르므로 하나를 꺼 두어도 유지되지 않습니다([architecture.md](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/docs/architecture.md#output-and-certification)).
- **추론한 관계마다 근거가 검토 단계까지 따라갑니다.** 승인자는 엣지 옆에서 방법, 값 포함 비율, 판정 이유를 봅니다. Auto Ontology v1.4.0 에 저장된 연결에는 어떻게 찾았는지가 없습니다.
- **이력.** `as_of` 와 `known_at` 으로 특정 날짜에 그래프가 무엇을 말했는지, 그때 무엇을 알고 있었는지 답합니다. Auto Ontology 문서에는 비슷한 기능이 없습니다.
- **BIRD 관계 탐지.** 모든 LLM 호출에 같은 Claude 모델을 썼습니다(Auto Ontology 커밋 `3997bd8`, 2026-11-24, [bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md)).

  | DB 70개, 선언된 키 637개 | governed-ontology `--llm-naming` | Auto Ontology |
  | --- | --- | --- |
  | 찾은 키(재현율) | 418 (66%) | 303 (48%) |
  | 정밀도 | 93% | 89% |
  | LLM 호출 | 70 | 2,770 |
  | 시간 | 12분 | 152분 |

  Auto Ontology 의 호출은 용어, 설명, SQL 속성도 함께 쓰므로 호출 수는 같은 작업이 아니라 비용을 비교한 것입니다. 각 방식은 한 번씩 돌렸습니다. Auto Ontology v1.4.0 은 측정한 커밋보다 269커밋 뒤이며, v1.4.0 으로는 **다시 돌리지 않았습니다**.
- **LLM 없이도 돌아갑니다.** 초안이 반복 가능하고 데이터가 망 밖으로 나가지 않습니다.

## Auto Ontology 가 나은 점

- **원천이 많습니다.** 데이터베이스 엔진 11종, governed-ontology 는 PostgreSQL 과 MariaDB/MySQL.
- **한 번 돌려 얻는 시맨틱 레이어가 풍부합니다.** 모든 테이블의 용어와 동의어, 컬럼 설명, 쿼리 이력에서 뽑은 SQL 속성, 브리지 테이블, 복사된 스키마를 묶는 용어 패밀리. governed-ontology 도 라벨 의미, 용어, 규칙, 지표 초안을 쓰지만 쿼리 이력은 읽지 않습니다.
- **질문에 답합니다.** text-to-SQL 에이전트가 채팅, `check_answerable`, `ask_question` 으로 답과 SQL, 풀이 단계를 돌려줍니다. governed-ontology 는 그래프와 정의를 내줄 뿐이고 쿼리를 쓰는 에이전트는 사용자 몫입니다. Auto Ontology README 는 BIRD-Interact 와 BEAVER 리더보드 1위라고 밝힙니다(우리는 **미검증**).
- **naming 규칙이 필요 없습니다.** 비공개 레거시 데이터셋에서 아무 도움 없이 관계 11개 중 7개나 8개를 찾았습니다. governed-ontology 0.15.0 은 같은 데이터에서 사람이 컬럼 이름을 읽고 쓴 naming 규칙으로 9개, 일반적인 규칙으로 5개를 찾습니다. 두 번째 비공개 데이터셋에서는 직접 쓴 파일로 26개 중 15개, 일반적인 파일로는 0개입니다. 로컬 벡터 유사도(`--vector`, 0.16.0, LLM 없음)를 켜면 일반적인 파일로 11개 중 10개, 26개 중 21개를 찾습니다(아래 비공개 데이터셋 참고).
- **키가 아닌 대상.** governed-ontology 는 기본 키나 유니크 키로만 잇습니다. 대상에 기본 키가 없거나 복합 키의 일부인 BIRD hockey DB 에서 governed-ontology 는 40개 중 0개, Auto Ontology 는 7개를 찾았습니다.
- **모델 선택.** 자체 호스팅 NIM 을 포함해 OpenAI 호환 엔드포인트라면 무엇이든 쓸 수 있어 로컬 모델로 전 과정을 자체 인프라 안에서 돌릴 수 있습니다. governed-ontology 의 LLM 옵션은 Claude 만 지원합니다.
- **교환 형식.** Ossie YAML 가져오기, 내보내기. governed-ontology 는 자체 spec 형식만 있습니다.
- **운영.** 채팅이 있는 웹 UI, SSO, 더 많은 릴리스와 기여자. governed-ontology 는 기여자 1명의 알파이고, LLM 옵션은 실험 단계입니다. Anthropic SDK 호출은 스텁 클라이언트로만 테스트했습니다([guide.md](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#inferring-relations)).

## 둘 다 약한 점

- **텍스트 안에만 있는 관계.** 두 도구 모두 값이 키와 맞는 컬럼이 있어야 하므로, 자유 텍스트 안 언급으로만 존재하는 관계는 설계상 둘 다 찾지 못합니다(각 도구 문서 기준, 측정하지 않음).
- **LLM 출력이 흔들립니다.** 두 도구 모두 초안 단계에서 LLM 을 부릅니다. governed-ontology 의 LLM 초안은 달라집니다(BIRD dev 에서 백엔드 두 개가 68개와 69개). Auto Ontology 는 벤치에서 DB 마다 한 번만 돌렸고, 아래 비공개 데이터셋에서는 세 회차가 한쪽에서 11개 중 8, 8, 7개, 다른 쪽에서 26개 중 15, 9, 12개를 찾았습니다. 두 도구 모두 관계를 쓰기 전에 사람이 검토해야 합니다.
- **정답이 불완전합니다.** BIRD 의 선언된 외래 키에는 실제 참조 일부가 빠져 있어 두 도구의 "틀린" 엣지에 실제 관계가 섞여 있고, BIRD 의 컬럼 이름은 대부분의 레거시 스키마보다 깔끔합니다. 위 재현율은 두 도구 모두 낙관적인 수치로 읽어야 합니다.
- **형식 온톨로지가 아닙니다.** 둘 다 클래스 계층이나 공리를 모델링하지 않습니다. governed-ontology 는 이를 명시하고, Auto Ontology 문서에서는 용어, 용어 패밀리, 관계만 찾았고 클래스 계층은 찾지 못했습니다(코드는 **미검증**).
- **모델로 나가는 데이터.** 기본 설정에서 governed-ontology 는 스키마를 Claude 로, Auto Ontology 는 스키마와 표본 값을 모델 엔드포인트로 보냅니다. Auto Ontology 는 PII 를 먼저 태깅할 수 있고(기본 꺼짐), governed-ontology 는 PII 탐지가 없으므로 개인정보가 있으면 `--llm-samples` 를 끄고 둡니다.

## 측정

| 무엇 | 출처 | 결과 |
| --- | --- | --- |
| 두 도구 관계 탐지, 같은 모델 | 공개 BIRD DB 70개, 이 레포의 [bench](https://github.com/workdd/governed-ontology/blob/main/bench/README.md), Auto Ontology 커밋 `3997bd8` | 위 표 |
| 비공개 레거시 PostgreSQL 데이터셋 관계 탐지 | governed-ontology 0.10.1, 0.11.0, 0.15.0, 0.16.0 을 2026-12-22 이 문서를 위해 실행, Auto Ontology 앱 1.3.0 의 2026-11-23, 24 실행 결과 재사용 | 아래 비공개 데이터셋 |
| 비공개 MariaDB 데이터셋 관계 탐지 | governed-ontology 0.13.0, 0.15.0, 0.16.0, 2026-12-22 에 이 문서를 위해 실행. Auto Ontology 의 2026-11 실행 결과 재사용 | 아래 비공개 데이터셋 |

BIRD 수치는 공개 데이터에서 왔습니다. 비공개 수치는 집계값뿐이고 데이터를 공개할 수 없어 이 레포로 재현할 수 없습니다. 이 문서를 위해 `demos/shop` 데이터로 새로 비교하지는 않았습니다. BIRD 벤치가 이미 공개 데이터로 둘을 비교하고 있고, shop 의 관계는 모두 선언돼 있기 때문입니다.

### BIRD 관계 탐지

두 도구 모두 스키마에 선언되지 않은 관계를 찾으므로 그 부분을 측정했습니다. 공개 [BIRD](https://bird-bench.github.io/) 데이터베이스 70개(dev 10개, train 60개)에서 외래 키를 지우고 정답으로 썼습니다(컬럼 쌍 637개). LLM 호출은 모두 같은 Claude 모델을 썼습니다.

![BIRD 데이터베이스 70개의 선언된 키 637개: governed-ontology 418개, Auto Ontology 303개 발견, LLM 호출 70번 대 2,770번](https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/agreement.svg)

- 선언된 키 637개 중 governed-ontology 는 418개(66%), Auto Ontology 는 303개(48%)를 찾았습니다. 함께 찾은 것이 249개, governed-ontology 만 찾은 것이 169개, Auto Ontology 만 찾은 것이 54개, 둘 다 놓친 것이 165개입니다.
- 정밀도는 93% 대 89% 입니다(틀린 엣지 31개, 37개). 틀린 엣지 중에는 `tags.wikipostid -> posts.id` 처럼 실제로 참조하지만 BIRD 가 선언하지 않은 관계도 있습니다.
- LLM 호출은 70번 대 2,770번, 시간은 12분 대 152분입니다. Auto Ontology 의 호출에는 용어, 지표, 설명 생성도 들어 있습니다. governed-ontology 는 이것을 `--llm-describe` 로 만들고 0.6.0 부터 기본으로 켜져 있습니다. 이 비교는 그것 없이 돌렸습니다.

![DB 별 재현율: governed-ontology 가 높은 DB 31개, 같은 DB 30개, Auto Ontology 가 높은 DB 9개](https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/recall_scatter.svg)

- DB 별로 보면 governed-ontology 가 더 많이 찾은 DB 가 31개, Auto Ontology 가 더 많이 찾은 DB 가 9개, 같은 DB 가 30개입니다.
- governed-ontology 가 뒤처진 키는 대부분 기본키나 유니크 키가 아닌 컬럼을 가리키는 키(governed-ontology 는 이 두 가지로만 연결합니다), 복합키, `c_nationkey -> n_nationkey` 처럼 자기 테이블 이름이 붙은 컬럼입니다. 사례와 DB 별 결과: [bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md)

같은 비교를 codebase_community 그래프로 그리면 다음과 같습니다(전체 DB: [bench/graphs](https://github.com/workdd/governed-ontology/tree/main/bench/graphs)).

![codebase_community 테이블 그래프, 키마다 어느 도구가 찾았는지 색으로 표시](https://raw.githubusercontent.com/workdd/governed-ontology/main/bench/graphs/codebase_community.svg)

- `users` 로 가는 키는 두 도구 모두 찾았습니다. `posts` 로 가는 키 중 자기 참조 `posts.parentid` 를 포함한 4개를 Auto Ontology 가 놓쳤고, governed-ontology 는 13개를 모두 찾았습니다.
- 다른 방식(dev 10개 기준): 테이블마다 한 번 호출하는 `--llm-propose`(68번)는 키를 하나 더 찾습니다. LLM 판정(`--llm`)을 더하면 호출만 367번 늘고 찾은 키는 같습니다([bench/relations.svg](https://github.com/workdd/governed-ontology/blob/main/bench/relations.svg)).
- [#38](https://github.com/workdd/governed-ontology/issues/38) 이후, 코드에 이름 규칙이 없는 상태로 측정했습니다. dev 의 Auto Ontology 결과는 이전 실행 결과이고, train 은 같은 Auto Ontology 커밋으로 돌렸습니다. recall 은 낙관적인 값으로 보세요. BIRD 의 컬럼 이름은 대부분의 레거시 스키마보다 깔끔합니다. 명명 관례 단계는 dev 10개로 이전에 측정한 뒤 설계했고, train 60개는 이번 측정 전에 쓰지 않았습니다.

방법, 주의할 점, 재현 명령: [bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md)

## 비공개 데이터셋

BIRD 의 이름은 대부분의 레거시 스키마보다 깔끔해서, 비공개 데이터셋 두 개로도 두 도구를 비교했습니다. 데이터 이름, 소유 기관, 표와 컬럼 이름은 싣지 않고 데이터 특성과 집계 결과만 적습니다. 비공개 데이터에서 governed-ontology 는 외부 LLM 없이(`--naming FILE --no-llm-describe`) 돌렸으므로 LLM 옵션 결과는 **측정 안 함**입니다. Auto Ontology 수치는 같은 관리자가 앞서 돌린 결과이고, 이 문서를 위해 **다시 돌리지 않았습니다**. 정답 목록이 늘었을 때는 저장된 결과를 다시 채점했습니다.

**정답 목록은 2026-12-22 에 늘었습니다.** `--vector` 가 목록 밖 엣지를 데이터셋 A 에서 1개, B 에서 5개, 모두 6개 받아들였습니다. 사람이 아니라 AI 에이전트가 데이터의 근거로 하나씩 판정했습니다. 값이 키에 들어 있는 비율, 양쪽 컬럼의 이름과 샘플 값, 카디널리티, 대상이 키인지, 이어진 행의 다른 컬럼도 서로 맞는지를 봤습니다. 6개 모두 맞음이고 틀림과 애매는 없어서 정답은 A 가 10개에서 11개로, B 가 21개에서 26개로 늘었고, 아래 모든 행을 늘어난 목록으로 채점했습니다. 새 수치를 읽을 때 주의할 점이 두 가지 있습니다. 더한 관계는 governed-ontology 가 찾은 것이라 이 도구에 유리합니다. 또 B 의 5개 중 4개는 이미 목록에 있는 관계를 값이 같은 다른 컬럼으로 되풀이하므로, B 절에는 이를 뺀 수치도 적었습니다.

### 데이터셋 A: 코드 키에 외래 키가 없는 레거시 PostgreSQL

| 특성 | 값 |
| --- | --- |
| 엔진과 규모 | PostgreSQL 17. 스키마 3개에 표 11개, 컬럼 119개, 76,672행(표당 13~21,623행) |
| 키 | 모든 표에 기본 키가 있고, 정답 목록의 관계에는 선언된 외래 키가 하나도 없음. 대부분의 키는 짧은 고정 길이 코드(`char(3)`~`char(7)`)이고, 이를 가리키는 컬럼은 `varchar` |
| 이름 | 줄임말 컬럼 이름(영어와 한글 로마자 표기가 섞임). 이름 같은 텍스트 값은 한글, 코드는 ASCII |
| 관계 모양 | 키와 이름이 같은 참조 6개, 자기 참조 2개(상위, 가상 상위), 키와 이름이 다른 참조 2개, 표 3개의 키와 이름이 같은 참조 1개(2026-12-22 에 추가). 11개 중 5개는 스키마를 넘나듦. 2개는 서로 다른 값이 하나뿐(124행이 모두 같은 코드) |
| 개인정보 | 두 도구가 읽기 전에 개인정보 칸을 마스킹했고, 두 도구 모두 같은 마스킹 사본을 읽음 |
| 정답 목록 | 값이 이어지는 관계 11개. 10개는 사람이 확인함. 그중 7개는 Auto Ontology 첫 실행 결과, 3개는 사람이 보강. 사람이 판정한 후보 21개 중 나머지 11개는 뺌(내보내기에 id 가 빠져 판정할 수 없는 8개, 코드 관계를 이름 컬럼으로 중복한 2개, 값이 없는 1개). Auto Ontology 결과에서 출발한 목록이라 두 도구가 모두 놓친 관계는 목록에 없을 수 있음. 11번째는 `--vector` 가 찾았고 에이전트가 판정해 더함(아래) |

| 정답 관계 11개 | 찾음 | 틀림 | LLM 호출 | 1회 시간 |
| --- | --- | --- | --- | --- |
| Auto Ontology 앱 1.3.0(커밋 `fc43a826`), `claude` CLI 로 Claude 호출, 3회 | 8, 8, 7(합집합 10, 세 회차 모두 5) | 0 | 62, 임베딩 호출 67 별도 | 약 3분(compile) |
| governed-ontology 0.10.1, spec 하나에 스키마 하나, naming 파일 A / B | 0 / 1 | 0 | 0 | 약 3초 |
| governed-ontology 0.11.0, 스키마 3개를 spec 하나로, naming 파일 A / B | 5 / 8 | 0 | 0 | 약 9초 |
| 같은 조건에서 기본값 0.95 대신 `--threshold 0.8`, naming 파일 A / B | 6 / 10 | 0 | 0 | 약 9초 |
| governed-ontology 0.15.0, 스키마 3개를 spec 하나로, naming 파일 A / B | 5 / 9 | 0 | 0 | 약 1초 |
| 같은 조건에 `--threshold 0.8`, naming 파일 A / B | 6 / 10 | 0 | 0 | 약 1초 |
| governed-ontology 0.16.0, naming 파일 A 에 `--vector`(`hash` 와 e5-small 결과 같음) | 10 | 0 | 0 | 약 14초(`hash`), 22초(e5-small) |
| 같은 조건에 `--threshold 0.8` | 11 | 0 | 0 | 약 14초, 22초 |

- **naming 파일 A** 는 패턴 하나 `{key}`(참조 컬럼이 키와 이름이 같음)뿐이고, 데이터를 보지 않고 썼습니다. **파일 B** 는 자기 참조 2개를 위한 접두사와, 키와 이름이 다른 코드 컬럼 2개를 위한 패턴과 별칭을 더했습니다. 관리자가 컬럼 이름을 읽고 정답 목록이 있다는 것을 알면서 썼으므로, 사람이 손으로 쓰는 naming 의 상한으로 봐야 합니다.
- 두 번째 회차는 Auto Ontology 에 머지되지 않은 PR([#647](https://github.com/NVIDIA/auto-ontology/pull/647))을 적용했고, 나머지 두 회차는 적용하지 않았습니다. 관리자 기록에는 결과 파일이 덮어써진 네 번째 회차(처음 10개 중 5개)가 있습니다(**미검증**). 첫 회차는 2026-12-22 에 더한 관계도 찾아서 7개에서 8개가 됐습니다. 나머지 두 회차는 같은 컬럼을 같은 id 를 담은 옆 표로 이었고, 첫 회차는 이 표들 사이의 연결을 하나 더 제안했습니다. 이 연결들은 판정하지 않았고 맞음도 틀림도 아닌 것으로 셉니다. LLM 호출 수와 시간은 한 회차 로그 기준입니다.
- governed-ontology 는 LLM 을 부르지 않아 매번 같은 결과가 나옵니다. 시간은 SSH 터널로 스키마를 읽는 것까지 포함한 `init` 전체이고, 0.11.0 은 스키마 3개를 읽고 후보를 더 많이 재므로 더 걸립니다. 0.15.0 은 판정자가 없으면 이름 규칙이 없는 후보의 값을 읽지 않아([#193](https://github.com/workdd/governed-ontology/issues/193)) 약 1초입니다. 두 버전 모두 PyPI 에서 설치했고, 원천을 복사하지 않고 읽기 전용 세션으로 그대로 읽었습니다.
- **`--vector`**(0.16.0, [가이드](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#vector-candidates-no-llm))는 값이 키 안에 있지만 이름이 어떤 규칙에도 맞지 않는 후보를, 같은 머신에서 도는 임베딩 모델로 점수 매겨 평균 쌍보다 비슷하고 키가 촘촘한 정수 범위가 아니면 받아들입니다. 내장 `hash` 임베더와, 노트북 CPU 에서 sentence-transformers 로 돌린 `intfloat/multilingual-e5-small` 로 돌렸고 둘이 같은 엣지를 받아들였습니다. 0.15.0 이 판정자 없이 건너뛰는 값을 읽으므로 더 걸립니다. 0.16.0 행은 처음에 PR 코드로 돌렸고, `hash` 행은 PyPI 에 릴리스된 0.16.0 으로도 같은 결과가 나왔습니다.
- **더한 관계**는 잘라 낸 텍스트 조각을 id 로 원래 텍스트에 잇습니다. 에이전트는 맞음으로 판정했습니다. 값 256개가 모두 대상의 기본 키에 있고, 이어진 256쌍이 모두 문서와 쪽이 같으며, 조각 256개 중 254개의 첫머리가 가리키는 행의 텍스트 안에 있습니다. 사람은 이 표들이 속한 묶음을 정답에서 뺐는데, 그 후보들에 필요한 id 가 내보낸 자료에 없었기 때문입니다. 이 쌍의 id 는 있습니다. `--vector` 없이는 어느 버전도 두 naming 파일로 이 관계를 받아들이지 않습니다. 같은 이름의 키를 가진 표가 3개이기 때문입니다.

결과 해석:

- **0.10.1 에서 0.11.0 으로 오며 governed-ontology 는 11개 중 0개나 1개에서 5개나 8개로 늘었고, 틀린 것은 없습니다.** 차이를 만든 두 제약을 0.11.0 이 모두 풀었습니다. spec 하나가 스키마 여러 개를 읽고([#173](https://github.com/workdd/governed-ontology/issues/173)), 11개 중 5개가 스키마를 넘나듭니다. `varchar` 컬럼을 `char(n)` 키와 채움 공백 없이 비교하고([#171](https://github.com/workdd/governed-ontology/issues/171)), 11개 중 3개가 이것이 필요합니다.
- **0.11.0 은 파일 B 로 기본 임계값에서 11개 중 8개를 찾아 Auto Ontology 의 8, 8, 7개와 비슷합니다.** 놓친 3개 중 하나는 `--vector` 만 찾는 관계이고, 나머지 두 개는 서로 다른 값 중 키에 있는 비율이 26/31(84%), 13/14(93%)입니다. `--threshold 0.8` 에서는 10개를 찾고 여기서는 틀린 것이 없습니다. 기본값은 0.95 로 둡니다. 다른 데이터에서 0.8 이 무엇을 더 받아들이는지는 측정하지 않았고, Auto Ontology 의 값 확인도 84% 인 관계를 적어도 한 회차에서 버렸습니다.
- **0.15.0 은 파일 B 로 기본 임계값에서 11개 중 9개를 찾습니다.** 13/14(93%)이던 관계에는 공백만으로 된 값이 하나 있었습니다. 0.15.0 은 빈 문자열과 공백만 있는 문자열을 값으로 세지 않으므로([#186](https://github.com/workdd/governed-ontology/issues/186)) 13/13 이 됩니다. 84% 인 관계는 여전히 `--threshold 0.8` 이 필요합니다. 나머지는 같습니다. 이 데이터셋은 모든 표가 키를 선언하므로 0.15.0 의 데이터에서 찾은 키는 쓰이지 않습니다.
- **`--vector` 를 켜면 일반적인 파일 A 로도 `--vector` 없는 손으로 쓴 파일 B 보다 하나 더 찾습니다. 기본 임계값에서 11개 중 10개, 0.8 에서 11개 모두이고, 틀린 것도 LLM 호출도 없습니다.** 벡터 단계가 자기 참조 2개, 키와 이름이 다른 코드 컬럼 2개, 텍스트 조각과 원래 텍스트의 연결 1개를 더합니다. 촘촘한 키 규칙이 없던 시제품은 틀린 엣지 10개를 받아들였는데, 모두 일련번호 id 안에 들어가는 길이, 쪽 번호 같은 카운터였습니다.
- **약한 점은 naming 파일과 얇은 근거입니다.** Auto Ontology 는 naming 파일이 필요 없고, governed-ontology 는 파일 A 만으로는 5개, 0.8 에서 6개를 찾습니다. 서로 다른 값이 하나뿐인 두 관계는 이름 규칙으로 1/1 값에서 통과하므로 검토자에게 약한 근거입니다. `--vector` 가 여기서 그 차이를 메우지만, 더하는 코드 컬럼 2개는 서로 다른 값이 하나씩이고 유사도도 평균 쌍보다 조금 높을 뿐이라(`z` 0.05~0.5) 검토자에게는 얇은 근거입니다.

### 데이터셋 B: MariaDB, 모든 컬럼이 문자열이고 선언된 키가 없음

| 특성 | 값 |
| --- | --- |
| 엔진과 규모 | MariaDB 11.4. 데이터베이스 3개에 표 33개, 컬럼 474개, 행 2,674개(표당 1~940) |
| 출처 | 운영 DB 내보내기를 그대로 적재. 모든 컬럼이 문자열(`varchar`, `longtext`)이고 기본 키, 고유 키, 외래 키를 선언한 표가 없습니다. Auto Ontology 는 2026-11 에 같은 행을 PostgreSQL 사본에서 읽었고, governed-ontology 는 0.13.0 부터 지원하는 MariaDB 에서 읽었습니다([#178](https://github.com/workdd/governed-ontology/pull/178)) |
| 정답 목록 | 원천 컬럼을 그대로 쓰고 값이 실제로 이어지는(데이터로 확인) 관계 26개. 처음 21개와, `--vector` 가 찾고 에이전트가 맞음으로 판정한 5개(아래). 이와 별도로 원천에 키 컬럼이 없는 관계 14개 |

| 정답 목록의 관계 26개 | 찾음 | 틀림 | LLM 호출 | 1회 시간 |
| --- | --- | --- | --- | --- |
| Auto Ontology, Claude, 3회(2026-11, 정확한 커밋은 기록에 없음) | 15, 9, 12. 14개 중 0 | 0 | 기록에 없음 | 약 460초, 2.65달러 |
| governed-ontology 0.13.0, 원천 그대로, naming 파일 A / B | 0 / 0 | 0 | 0 | 약 1~6초 |
| governed-ontology 0.13.0, 데이터로 키를 선언(아래), naming 파일 A / B | 0 / 12 | 4 / 6 | 0 | 약 80초 |
| 같은 조건에 `--threshold 0.8`, naming 파일 A / B | 0 / 14 | 6 / 6 | 0 | 약 80초 |
| governed-ontology 0.15.0, 원천 그대로(데이터에서 키를 찾음), naming 파일 A / B | 0 / 15 | 0 / 0 | 0 | 약 1.5초 |
| 같은 조건에 `--threshold 0.8`, naming 파일 A / B | 0 / 16 | 0 / 0 | 0 | 약 1.5초 |
| governed-ontology 0.15.0, 데이터로 키를 선언(0.13.0 과 같은 사본), naming 파일 A / B | 0 / 15 | 6 / 0 | 0 | 약 1.5초 |
| governed-ontology 0.16.0, 원천 그대로, naming 파일 A / B 에 `--vector`(`hash` 와 e5-small 결과 같음) | 21 / 21 | 0 / 0 | 0 | 약 95초(`hash`), 105초(e5-small) |
| 같은 조건에 `--threshold 0.8`, naming 파일 A / B | 22 / 22 | 0 / 0 | 0 | 약 95초, 105초 |
| governed-ontology 0.16.0, 데이터로 키를 선언, naming 파일 A / B 에 `--vector` | 15 / 21 | 6 / 0 | 0 | 약 90초, 100초 |

- **원천 그대로면 0.13.0 은 아무것도 찾지 못합니다.** 표는 기본 키가 있어야 정점이 되는데 33개 중 기본 키를 선언한 표가 없어서 이을 대상이 없습니다. Auto Ontology 는 데이터로 고유성을 판단하므로 선언된 키가 필요 없습니다. **0.15.0 도 그렇습니다**([#188](https://github.com/workdd/governed-ontology/issues/188)). 키를 하나도 선언하지 않은 표는 모든 행에서 값이 서로 다르고 NULL 도 빈 값도 아닌 컬럼을 기본 키로 받고, spec 에는 데이터에서 찾은 키라고 표시됩니다. 33개 표 모두 키를 받았고, 그중 32개는 아래 스크립트가 고른 것과 같은 컬럼입니다.
- **데이터로 키를 선언**한 조건은 33개 표의 사본에, 정답 목록을 보지 않는 스크립트가 값이 모두 다르고 NULL 이 없는 첫 컬럼(관례적인 식별자 이름 우선)에 기본 키를, 그런 다른 컬럼마다 고유 키를 선언한 것입니다. 모든 표에 기본 키가 생겼습니다. governed-ontology 에 원천을 맞춰 주는 사람이 할 법한 준비이므로, 지금의 도구로 기대할 수 있는 상한입니다.
- **naming 파일 A** 는 이번에도 `{key}` 하나뿐입니다. **파일 B** 는 패턴 3개(`{table}_id`, `{table}_{key}`, `{table}`)와 별칭 1개를 더했고, 관리자가 컬럼 이름을 읽고 정답 목록이 있다는 것을 안 뒤에 썼습니다.
- **틀림**은 받아들였지만 실제가 아닌 관계입니다. 0.13.0 기준으로 파일 A 에서는 4개(0.8 에서 6개)가 정답 목록의 컬럼을, 키 값을 공유하지만 실제로 가리키는 표가 아닌 다른 표로 이었습니다. 파일 B 에서는 5개가 자기 행의 키를 그대로 복사한 컬럼으로 표를 자기 자신에게 이었고, 1개는 두 컬럼이 공유하는 유일한 값인 빈 문자열로 이어졌습니다. 이 밖에 파일 B 로 7~8개(A 로 8~9개)가 정답 목록 밖이지만 값으로 이어지는 관계입니다. 데이터셋 A 에서 Auto Ontology 가 더 낸 다른 연결처럼 판정하지 않았고 틀림으로 세지 않았습니다.
- **0.15.0 은 틀린 관계의 종류마다 이 데이터셋에 기대지 않는 규칙으로 없앴습니다.** 자기 참조는 컬럼이 자기 행의 키와 같은 행이 절반 이상이면 버리고([#191](https://github.com/workdd/governed-ontology/issues/191)), 빈 문자열과 공백만 있는 문자열은 값이 아니며(#186), 데이터에서만 고유한 키는 그 표를 키 이름의 주인으로 만들지 않습니다. 그래서 `{key}` 패턴만으로는 부모 행마다 한 행씩 있는 곁 표로 참조를 보내지 않습니다(#188). 원천 그대로에서 0.15.0 은 두 파일 모두 정답 목록 밖의 관계를 하나도 받아들이지 않았습니다. 데이터로 키를 선언한 사본에서는 선언된 고유 키를 믿으므로 파일 A 가 여전히 6개를 그 곁 표로 보내고, 두 파일 모두 정답 목록 밖이지만 값으로 이어지는 관계 9개를 받아들입니다(틀림으로 세지 않음). 파일 B 는 틀린 것이 없습니다.
- 시간은 SSH 터널을 거친 `init` 전체입니다. 0.13.0 에서는 대부분이 이름 규칙이 없는 후보의 값 확인이었고, 이 후보들은 판정자(`--llm`)가 없어 결국 버려졌습니다. 0.15.0 은 판정자가 없으면 이 확인을 건너뜁니다(#193). 원천은 `SELECT` 권한만 있는 계정으로 읽었습니다.
- 0.16.0 행은 같은 내보낸 자료로 같은 행을 다시 만들어(준비한 사본은 같은 키 스크립트로) 2026-12-22 에 PR 코드로 쟀고, `--vector` 없이 돌리면 0.15.0 행과 같은 결과가 나왔습니다. PyPI 에 릴리스된 0.16.0 도 원천 그대로에서 `hash` 로 같은 결과를 냈습니다. `--vector` 는 0.15.0 이 판정자 없이 건너뛰는 이름 없는 후보의 값을 모두 읽으므로 한 번에 약 90초가 다시 걸립니다. **벡터 단계가 받아들인 엣지 중 틀린 것은 없습니다.** 준비한 사본에서 파일 A 의 틀림 6개는 0.15.0 행과 같은 이름 규칙 엣지입니다.
- **더한 관계 5개**는 모두 값의 100% 가 대상의 키에 있고, 에이전트는 하나하나 맞음으로 판정했습니다. 4개는 두 번째 이름의 소유자 컬럼이 소유자 표를 가리키는 것입니다. 모든 행에서 이미 목록에 있는 소유자 컬럼과 값이 같으므로, 참조로는 맞지만 새로운 사실은 아닙니다. 다섯 번째는 행이 복사해 온 원본 행을 가리키는 것입니다. 940행 중 40행에 값이 있고 자기 자신을 가리키는 행은 없으며, 40행 모두 원본이 더 먼저 만들어졌고 크기가 같거나 작으며 소유자와 종류가 같습니다. **같은 관계를 한 번씩만 세면** 목록은 22개이고, 원천 그대로에서 `--vector` 는 17개(0.8 에서 18개), `--vector` 없는 파일 B 는 15개(0.8 에서 16개), Auto Ontology 는 15, 9, 12개를 찾습니다. Auto Ontology 의 저장된 세 회차 결과에는 이 5개가 하나도 없습니다.

이 결과가 보여 주는 것:

- **0.13.0 은 원천을 먼저 준비해야 했고, 0.15.0 은 그럴 필요가 없습니다.** 원천 그대로에 직접 쓴 naming 파일을 주면 0.15.0 은 기본 임계값에서 26개 중 15개, 0.8 에서 16개를 찾아 Auto Ontology 의 9~15개 범위 위쪽에 있고, 틀린 것이 없습니다. 0.13.0 은 준비한 사본에서 12개와 14개, 틀림 6개였습니다.
- **`--vector` 없이는 naming 파일이 여전히 중요합니다.** 일반적인 파일 A 로는 0.15.0 도 26개 중 하나도 찾지 못합니다(틀린 것도 없음). 참조 컬럼이 키가 아니라 대상 표 이름을 따라 붙기(`{table}_id`) 때문입니다. Auto Ontology 는 naming 파일이 필요 없습니다.
- **`--vector` 를 켜면 여기서는 그렇지 않습니다.** 원천 그대로에서 일반적인 파일 A 에 `--vector` 를 켜면 26개 중 21개(0.8 에서 22개)를 찾고, 틀린 것도 LLM 호출도 없습니다. 직접 쓴 파일 B 에 `--vector` 를 켠 것과 같고, Auto Ontology 의 9~15개보다 많습니다. 아래 놓친 관계는 값과 키 문제라 유사도 점수로는 바뀌지 않습니다.
- **놓친 관계는 이름이 아니라 도구가 요구하는 근거 때문입니다.** 처음 21개 가운데 `--vector` 없는 파일 B 가 기본 임계값에서 놓친 것은 6개입니다. 2개는 데이터에서 고유하지 않은(그래서 키가 아닌) 컬럼을 가리키고, 2개는 문자열 하나에 id 목록이 들어 있고, 1개는 서로 다른 값의 82% 만 키에 있으며(0.8 에서 찾음), 1개는 파일 B 의 이름 규칙에 맞지 않아 판정자가 필요합니다. 빈 값을 세지 않으므로 67% 와 92% 였던 관계 3개는 이제 모두 이어집니다.
- **0.13.0 에서 틀린 관계를 만든 데이터 특성은 이제 규칙이 됐습니다.** 자기 행의 키를 복사한 컬럼, 값으로 취급된 빈 문자열, 작은 곁 표에서만 고유해 보이는 키입니다. 추론한 관계와 데이터에서 찾은 키는 여전히 검토자가 모두 읽어야 하며, `diff` 가 둘 다 `[INFERRED]` 로 표시합니다.
- 키 컬럼이 없는 관계는 두 도구 모두 복원하지 못했고, `--vector` 도 마찬가지입니다. 참조를 담은 컬럼만 점수 매기기 때문입니다.


## 언제 무엇을 쓰나

| 상황 | 선택 |
| --- | --- |
| 분석가가 여러 원천에 자연어로 업무 질문을 하고 답에 SQL 이 붙어야 함 | Auto Ontology |
| 사람마다 볼 수 있는 범위가 다른 데이터를 에이전트가 읽고, 유출이 가장 큰 실패임 | governed-ontology |
| 감사에서 누가 변경을 승인했는지, 과거 날짜에 데이터가 어땠는지 물음 | governed-ontology |
| 원천이 PostgreSQL 이나 MariaDB/MySQL 이 아니라 Snowflake, BigQuery, Databricks 등 | Auto Ontology |
| 외부 LLM 을 쓸 수 없음 | `--naming FILE --no-llm-describe` 로 governed-ontology, 이름이 규칙에 맞지 않는 컬럼에는 `--vector` 추가. 또는 자체 호스팅 모델로 Auto Ontology |
| 코드 키에 외래 키가 없는 레거시 PostgreSQL 이고, naming 규칙을 써 줄 사람이 없음 | 둘 다. 데이터셋 A 에서 Auto Ontology 는 도움 없이 11개 중 7개나 8개, governed-ontology 0.16.0 은 일반적인 naming 파일과 `--vector` 로 10개이고 매번 같은 결과 |
| 내보낸 데이터를 문자열로 적재한 것처럼 기본 키가 하나도 선언되지 않은 원천 | naming 규칙을 써 줄 사람이 있으면 둘 다. 데이터셋 B 에서 governed-ontology 0.15.0 은 원천 그대로 직접 쓴 naming 파일로 26개 중 15개, 틀림 0개, Auto Ontology 는 9~15개, 틀림 0개. 그 파일이 없으면 governed-ontology 0.16.0 은 `--vector` 와 일반적인 파일로 21개, 틀림 0개. `--vector` 없이는 0개 |
| 같은 데이터에 스키마의 naming 규칙을 써 줄 사람이 있음 | 둘 다. governed-ontology 0.15.0 은 데이터셋 A 에서 LLM 호출 없이 11개 중 9개(`--threshold 0.8` 에서 10개)를 찾고, 매번 같은 결과가 나옴 |
| 키가 복합 키이거나 키가 아닌 컬럼을 가리킴 | Auto Ontology 가 더 많이 찾음. governed-ontology 는 `--llm-propose` 로 복합 키를 다룸(BIRD dev 에서만 측정) |

### 같이 쓰는 방법

두 도구 사이 변환기가 없어 수작업 경로이며, 처음부터 끝까지 **테스트하지 않았습니다**.

1. 원천에 Auto Ontology 를 돌려 시맨틱 외래 키와 용어 설명을 읽습니다.
2. `init` 으로 governed-ontology spec 초안을 만들고, Auto Ontology 가 찾았지만 `init` 이 못 찾은 관계를 엣지 라벨로 직접 넣습니다. 손으로 넣은 엣지는 컬럼이 남아 있는 동안 `--from-spec` 재초안에서도 유지됩니다.
3. Auto Ontology 의 설명을 각 라벨 `meaning` 의 출발점으로 쓰고 검토합니다.
4. spec 을 제안, 승인, 적용하고 `load`, `audit` 합니다. 이때부터 관계가 어디서 왔든 접근, 이력, 승인이 모두 적용됩니다.
5. 통제된 접근이 필요한 에이전트에는 governed-ontology MCP 서버를 줍니다. 행 단위 접근이 중요하지 않은 분석 질문은 Auto Ontology 가 계속 답할 수 있습니다.

## 출처

- NVIDIA Auto Ontology v1.4.0: [README](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/README.md), [architecture.md](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/docs/architecture.md), [authentication.md](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/docs/authentication.md), [connections.md](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/docs/connections.md), [mcp.md](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/docs/mcp.md), [frontend/auth/access.json](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/frontend/auth/access.json), [스키마 마이그레이션](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/alembic/versions/c778a7d94c20_create_the_auto_ontology_schema.py) (`column__semantic_fk`), [PR #645](https://github.com/NVIDIA/auto-ontology/pull/645) (머지 안 됨, 닫힘)
- governed-ontology 0.10.0: [README](https://github.com/workdd/governed-ontology/blob/main/README.md), [guide.md: Inferring relations](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#inferring-relations), [guide.md: Meaning and terms](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#meaning-and-terms), [security.md](https://github.com/workdd/governed-ontology/blob/main/docs/security.md), [infer.py](https://github.com/workdd/governed-ontology/blob/main/src/governed_ontology/infer.py)
- BIRD 관계 벤치마크: [bench/README.md](https://github.com/workdd/governed-ontology/blob/main/bench/README.md), BIRD: [bird-bench.github.io](https://bird-bench.github.io/)
