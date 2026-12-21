# governed-ontology 와 NVIDIA Auto Ontology

[English](https://github.com/workdd/governed-ontology/blob/main/docs/comparison-auto-ontology.md) | **한국어**

| | 비교한 버전 | 출처 |
| --- | --- | --- |
| governed-ontology | 0.10.0 (커밋 `5a221ad`) | [github.com/workdd/governed-ontology](https://github.com/workdd/governed-ontology) |
| NVIDIA Auto Ontology | v1.4.0 (커밋 [`f6a2110`](https://github.com/NVIDIA/auto-ontology/tree/f6a21107b6da9522f470114262e692e54c0c796a), 2026-12-09) | [github.com/NVIDIA/auto-ontology](https://github.com/NVIDIA/auto-ontology) |

2026-12-21 에 governed-ontology 메인테이너가 썼습니다. 그 점을 감안해 읽어 주세요. 아래 주장은 모두 코드, 문서, 측정 결과에 링크했고, 직접 확인하지 못한 내용은 **미검증**으로 표시했습니다. 틀린 곳은 이슈로 알려 주세요.

## 한 줄 결론

두 도구는 맡는 범위가 다릅니다. **Auto Ontology 는 만들어 냅니다.** 여러 종류의 데이터베이스에서 시맨틱 레이어(용어, 설명, 조인, SQL 속성)를 생성하고, 자체 text-to-SQL 에이전트로 그 위에서 질문에 답합니다. **governed-ontology 는 통제합니다.** PostgreSQL 스키마 하나로 만든 그래프에서 행마다 누가 읽을 수 있는지, 특정 날짜에 그래프가 어땠는지, 변경마다 제안자가 아닌 사람이 승인했는지를 PostgreSQL 이 강제합니다. 초안은 Auto Ontology 가 더 많이 만들고, 초안이 나온 뒤에 벌어지는 일은 governed-ontology 가 더 많이 통제합니다.

## 한눈에 보기

| | governed-ontology 0.10.0 | Auto Ontology v1.4.0 |
| --- | --- | --- |
| **목적** | 관계형 데이터를 권한이 걸린 그래프로 옮김. 에이전트가 조회하는 온톨로지 그래프에 접근 권한, 이력, 변경 승인을 붙임 | 기업 메타데이터로 온톨로지를 생성하고 그 위에서 분석 질문에 답함 (text-to-SQL) |
| **입력 원천** | PostgreSQL 스키마 하나: 테이블, 키, `SELECT` 권한, 컬럼 주석 | 엔진 11종(PostgreSQL, MySQL, Databricks, Snowflake, ClickHouse, Trino, BigQuery, Kyuubi, HeavyDB, DuckDB, SQLite), 엔진이 제공하면 쿼리 이력, 저장된 SQL, Ossie YAML |
| **선언 안 된 관계 찾는 방법** | 명명 규칙(직접 쓰거나 Claude 가 스키마당 한 번 읽어 작성), 선택적으로 테이블별 LLM 제안이나 LLM 판정. 모든 후보는 고유값의 95% 이상이 대상의 기본 키나 유니크 키에 있어야 채택 | 테이블마다 LLM 이 외래 키 후보를 제안하고, 테이블을 가로질러 임베딩 검색과 LLM 선택으로 고른 뒤 고유값 비교와 실제 조인 결과로 확인 |
| **회차 간 재현성** | `--naming FILE` 과 `--no-llm-describe` 를 쓰면 `init` 이 LLM 을 부르지 않아 같은 스키마, 같은 데이터에서 같은 초안이 나옴. LLM 옵션을 쓰면 초안이 달라질 수 있음(BIRD dev 에서 백엔드 두 개가 68개와 69개). 적용된 그래프는 새 spec 버전이 승인될 때만 바뀜 | compile 대부분 단계에서 LLM 호출. 새로 돌리면 초안이 달라질 수 있고, 공개 데이터에서 얼마나 달라지는지는 **미검증**. compile 할 때마다 조인별 시맨틱 외래 키를 다시 고름 |
| **관계마다 남는 근거** | spec 에 방법, 값 포함 비율, 확인한 값 수, 판정 모델, 신뢰도, 이유. `diff` 가 승인자에게 `[INFERRED]` 로 표시 | v1.4.0 은 연결 자체만 저장(`column__semantic_fk`: 컬럼, 속성, `use_in_join_paths`). 어떻게 찾았는지 저장하자는 PR([#645](https://github.com/NVIDIA/auto-ontology/pull/645))은 머지되지 않고 닫힘 |
| **사람 검토, 승인** | spec 버전을 DB 에 저장. 제안, 제안자와 다른 역할의 승인, `min_approvals` 도달 시 인증, 적용 순서. 클라이언트가 아니라 트리거가 강제 | 전문가가 UI 나 API 로 용어, 설명, SQL 속성, 관계를 고치고 certified 로 표시. certified 는 검토했다는 표시이며 "에이전트의 검색 방식을 바꾸지 않음"([architecture.md](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/docs/architecture.md)) |
| **결과 저장소** | Apache AGE(Cypher), 일반 PostgreSQL 테이블(읽기 전용 SQL, 이웃, 경로), Neo4j Enterprise | PostgreSQL 테이블과 pgvector 임베딩. Ossie YAML 가져오기, 내보내기 |
| **접근 제어** | 라벨별, 행별(`row_acl`) PostgreSQL 행 수준 보안. 원본 권한에서 독자를 가져옴. 라벨 없는 매치와 엣지까지 막는 정책 생성. 역할별로 조회해 보는 `audit` | 앱 역할 `admin`, `viewer`([access.json](https://github.com/NVIDIA/auto-ontology/blob/f6a21107b6da9522f470114262e692e54c0c796a/frontend/auth/access.json)), SSO, API 토큰, 연결별 스키마, 테이블 허용, 거부 목록. 원본 데이터를 사용자별로 행 단위 필터링한다는 내용은 문서에서 찾지 못함(코드는 **미검증**) |
| **시점 조회** | AGE 와 일반 PostgreSQL 에서 `as_of`(유효 시점), `known_at`(적재 시점). Neo4j 는 미지원 | 문서에 없음 |
| **에이전트(MCP)** | DB 사용자 하나로 로그인하는 MCP 서버(또는 bearer 토큰마다 역할 하나). 읽기 전용 Cypher, SQL, `as_of`, 용어, 지표. REST API 도 있음 | 공개 API 위의 읽기 전용 MCP 서버: 용어 조회, `check_answerable`, `ask_question`(답, SQL, 행). REST API, 웹 채팅 |
| **라이선스** | Apache-2.0 | Apache-2.0 |
| **외부 LLM 의존** | 선택. 의미와 용어 초안은 기본으로 Claude(Anthropic SDK 나 로컬 `claude` CLI). `--no-llm-describe`, `--naming FILE` 이면 LLM 없이 동작. `--llm-samples` 를 주지 않으면 스키마만 나감 | compile 과 답변에 필수. 모델 역할 4개. 기본은 NVIDIA 엔드포인트, 자체 호스팅 NIM 을 포함한 OpenAI 호환 엔드포인트도 가능 |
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

- **원천이 많습니다.** 데이터베이스 엔진 11종, governed-ontology 는 PostgreSQL 만.
- **한 번 돌려 얻는 시맨틱 레이어가 풍부합니다.** 모든 테이블의 용어와 동의어, 컬럼 설명, 쿼리 이력에서 뽑은 SQL 속성, 브리지 테이블, 복사된 스키마를 묶는 용어 패밀리. governed-ontology 도 라벨 의미, 용어, 규칙, 지표 초안을 쓰지만 쿼리 이력은 읽지 않습니다.
- **질문에 답합니다.** text-to-SQL 에이전트가 채팅, `check_answerable`, `ask_question` 으로 답과 SQL, 풀이 단계를 돌려줍니다. governed-ontology 는 그래프와 정의를 내줄 뿐이고 쿼리를 쓰는 에이전트는 사용자 몫입니다. Auto Ontology README 는 BIRD-Interact 와 BEAVER 리더보드 1위라고 밝힙니다(우리는 **미검증**).
- **키가 아닌 대상.** governed-ontology 는 기본 키나 유니크 키로만 잇습니다. 대상에 기본 키가 없거나 복합 키의 일부인 BIRD hockey DB 에서 governed-ontology 는 40개 중 0개, Auto Ontology 는 7개를 찾았습니다.
- **모델 선택.** 자체 호스팅 NIM 을 포함해 OpenAI 호환 엔드포인트라면 무엇이든 쓸 수 있어 로컬 모델로 전 과정을 자체 인프라 안에서 돌릴 수 있습니다. governed-ontology 의 LLM 옵션은 Claude 만 지원합니다.
- **교환 형식.** Ossie YAML 가져오기, 내보내기. governed-ontology 는 자체 spec 형식만 있습니다.
- **운영.** 채팅이 있는 웹 UI, SSO, 더 많은 릴리스와 기여자. governed-ontology 는 기여자 1명의 알파이고, LLM 옵션은 실험 단계입니다. Anthropic SDK 호출은 스텁 클라이언트로만 테스트했습니다([guide.md](https://github.com/workdd/governed-ontology/blob/main/docs/guide.md#inferring-relations)).

## 둘 다 약한 점

- **텍스트 안에만 있는 관계.** 두 도구 모두 값이 키와 맞는 컬럼이 있어야 하므로, 자유 텍스트 안 언급으로만 존재하는 관계는 설계상 둘 다 찾지 못합니다(각 도구 문서 기준, 측정하지 않음).
- **LLM 출력이 흔들립니다.** 두 도구 모두 초안 단계에서 LLM 을 부릅니다. governed-ontology 의 LLM 초안은 달라집니다(BIRD dev 에서 백엔드 두 개가 68개와 69개). Auto Ontology 는 벤치에서 DB 마다 한 번만 돌려 회차 간 차이를 여기서 측정하지 않았습니다. 두 도구 모두 관계를 쓰기 전에 사람이 검토해야 합니다.
- **정답이 불완전합니다.** BIRD 의 선언된 외래 키에는 실제 참조 일부가 빠져 있어 두 도구의 "틀린" 엣지에 실제 관계가 섞여 있고, BIRD 의 컬럼 이름은 대부분의 레거시 스키마보다 깔끔합니다. 위 재현율은 두 도구 모두 낙관적인 수치로 읽어야 합니다.
- **형식 온톨로지가 아닙니다.** 둘 다 클래스 계층이나 공리를 모델링하지 않습니다. governed-ontology 는 이를 명시하고, Auto Ontology 문서에서는 용어, 용어 패밀리, 관계만 찾았고 클래스 계층은 찾지 못했습니다(코드는 **미검증**).
- **모델로 나가는 데이터.** 기본 설정에서 governed-ontology 는 스키마를 Claude 로, Auto Ontology 는 스키마와 표본 값을 모델 엔드포인트로 보냅니다. Auto Ontology 는 PII 를 먼저 태깅할 수 있고(기본 꺼짐), governed-ontology 는 PII 탐지가 없으므로 개인정보가 있으면 `--llm-samples` 를 끄고 둡니다.

## 측정

| 무엇 | 출처 | 결과 |
| --- | --- | --- |
| 두 도구 관계 탐지, 같은 모델 | 공개 BIRD DB 70개, 이 레포의 [bench](https://github.com/workdd/governed-ontology/blob/main/bench/README.md), Auto Ontology 커밋 `3997bd8` | 위 표 |

이 문서의 수치는 모두 공개 데이터나 각 도구의 문서에서 왔습니다. 이 문서를 위해 `demos/shop` 데이터로 새로 비교하지는 않았습니다. BIRD 벤치가 이미 공개 데이터로 둘을 비교하고 있고, shop 의 관계는 모두 선언돼 있기 때문입니다.

## 언제 무엇을 쓰나

| 상황 | 선택 |
| --- | --- |
| 분석가가 여러 원천에 자연어로 업무 질문을 하고 답에 SQL 이 붙어야 함 | Auto Ontology |
| 사람마다 볼 수 있는 범위가 다른 데이터를 에이전트가 읽고, 유출이 가장 큰 실패임 | governed-ontology |
| 감사에서 누가 변경을 승인했는지, 과거 날짜에 데이터가 어땠는지 물음 | governed-ontology |
| 원천이 PostgreSQL 이 아니라 Snowflake, BigQuery, Databricks 등 | Auto Ontology |
| 외부 LLM 을 쓸 수 없음 | `--naming FILE --no-llm-describe` 로 governed-ontology, 또는 자체 호스팅 모델로 Auto Ontology |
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
