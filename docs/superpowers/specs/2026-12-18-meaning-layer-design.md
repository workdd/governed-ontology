# 의미 계층: 온톨로지 초안에 설명, 동의어, 업무 용어를 붙이고 권한대로 내보낸다

## 01. 결론

- spec에 의미 계층을 더한다. 라벨마다 `meaning`(설명, 동의어, 속성 설명)을 두고, spec 최상위에 `terms`(업무 용어와 지표 정의)를 둔다.
- `init --llm-describe` 가 LLM으로 의미 초안을 쓴다. 초안은 지금의 제안, 승인, diff 단계를 그대로 거친다. 확정된 버전의 의미만 agent에게 나간다.
- 의미는 DB가 권한대로 걸러 내보낸다. 라벨 설명은 그 라벨을 읽을 수 있는 role만, 용어는 용어가 가리키는 라벨을 모두 읽을 수 있는 role만 받는다. MCP `labels` 와 새 `terms` 도구, REST `/v1/terms` 가 이것을 쓴다.

## 02. 왜 만드는가

- 지금 `init` 은 그래프의 뼈대(테이블 → 라벨, FK와 추론한 관계 → 엣지)만 만든다. agent가 "월매출"을 물으면 어느 라벨의 어느 속성을 어떻게 집계하는지 알 길이 없다.
- auto-ontology 같은 도구는 이 의미를 만들지만 권한을 다루지 않는다. 의미에 권한과 승인을 붙이는 것이 이 도구만의 자리다.
- 목표 사용자: 조직의 PostgreSQL 데이터를 agent에게 열어 주되, 권한 밖 데이터는 이름조차 보이지 않아야 하는 팀.

## 03. 목표, 범위 밖, 실패

| 구분 | 내용 |
| --- | --- |
| 목표 | 라벨과 속성에 설명, 동의어를 붙인다 |
| 목표 | 업무 용어와 지표를 정의하고, 정의가 쓰는 라벨을 명시한다 |
| 목표 | LLM이 초안을 쓰고, 사람이 고친 의미는 다시 초안을 뽑아도 남는다 |
| 목표 | 의미 변경이 diff에 나오고 승인 대상이 된다 |
| 목표 | 의미는 DB 함수가 role 권한으로 걸러 내보낸다 (AGE, plain PostgreSQL 모두) |
| 범위 밖 | 지표 식을 실행하는 기능. `expr` 는 agent가 읽는 설명이며 서버가 실행하지 않는다 |
| 범위 밖 | 쿼리 이력(`pg_stat_statements`)에서 용어 뽑기. 다음 단계 |
| 범위 밖 | 여러 시스템의 정의 맞추기, 벡터 검색, dashboard 화면 |
| 실패로 보는 것 | 라벨을 읽을 수 없는 role이 그 라벨의 설명, 동의어, 속성 설명, 그 라벨을 쓰는 용어 중 하나라도 받는 상태 |

## 04. 검토한 방법

| 방법 | 장점 | 단점 | 판단 |
| --- | --- | --- | --- |
| A. spec에 의미 계층 + LLM 초안 | 기존 승인, diff, 권한 장치를 그대로 쓴다 | 쿼리 이력 같은 실제 사용 근거는 없다 | 채택 |
| B. 쿼리 이력에서 용어 추출 | 실제로 쓰는 join과 집계가 근거가 된다 | 원본 DB 확장과 권한이 필요하다 | A 뒤에 입력으로 추가 |
| C. auto-ontology 기능 전체 재구현 | 기능 범위가 넓다 | 같은 자리에서 정면 경쟁, 유지 부담 | 제외 |

## 05. spec 형식

```yaml
labels:
  Order:
    kind: vertex
    source: { table: orders, key: [id] }
    readers: [sales]
    properties: [id, amount, status, ordered_at]
    meaning:
      description: 고객이 낸 주문 한 건
      synonyms: [구매, 주문서]
      properties:
        amount: 부가세를 포함한 결제 금액
        status: placed, shipped, cancelled 중 하나
      by: llm:claude-opus-5-5     # 초안을 쓴 주체. 기록용이며 다시 초안을 뽑을 때 판단에 쓰지 않는다
terms:
  monthly_revenue:
    name: 월매출
    definition: 취소되지 않은 주문 금액의 월별 합계
    expr: sum(amount) FILTER (WHERE status <> 'cancelled') GROUP BY date_trunc('month', ordered_at)
    labels: [Order]
    synonyms: [월 매출액]
    by: llm:claude-opus-5-5
```

- `meaning`, `terms` 는 비어 있으면 `to_dict` 에서 빠진다. 기존 spec의 digest가 바뀌지 않는다 (`store`, `naming` 과 같은 방식).
- 검증 규칙
  - `meaning.properties` 의 키는 그 라벨의 `properties` 에 있어야 한다. 엣지 라벨도 `meaning` 을 가질 수 있다.
  - 용어 키는 식별자, `labels` 는 1개 이상이고 모두 spec에 있는 라벨이어야 한다.
  - `expr` 는 문자열로만 검사한다. 실행하지 않으므로 SQL 문법 검사는 하지 않는다.
  - 용어의 `name`, `definition`, `expr`, `synonyms` 에 `labels` 밖 라벨의 이름이나 그 라벨의 원본 테이블 이름이 나오면 `validate` 가 거부한다 (06절).
  - 문자열 길이 상한: 설명 1,000자, `expr` 2,000자, 동의어 20개. LLM 출력이 spec을 부풀리지 않게 한다.
- `renamed_from` 으로 라벨 이름이 바뀌면 용어의 `labels` 도 새 이름을 써야 검증을 통과한다.

## 06. 권한대로 내보내기

- 라벨 의미: `meaning` 은 라벨 dict 안에 있으므로 지금의 `governed_ontology.label_shapes_for(g, who)` 가 그대로 걸러 준다. 이 함수는 role이 SELECT할 수 있는 라벨만 돌려준다. 바꿀 것은 없고, `labels` 도구가 `meaning` 을 응답에 싣기만 하면 된다.
- 용어: 새 SQL 함수 `governed_ontology.terms_for(g text, who name)` 를 `label_shapes_for` 와 같은 SECURITY DEFINER 방식으로 둔다. 적용된 버전의 `terms` 중 `labels` 의 모든 라벨에 `who` 가 SELECT 권한을 가진 것만 돌려준다. `terms(g)` 는 `current_user` 로 부르는 SECURITY INVOKER 래퍼다.
- 용어 본문에 `labels` 에 없는 라벨 이름이 들어 있으면 그 라벨을 못 읽는 role에게 이름이 새어 나간다. DB 함수로는 막을 수 없으므로 `Spec.validate` 가 막는다. 그래서 `init`, `propose`, `apply` 어느 단계에서도 이런 spec은 통과하지 못한다.
  - 대조 방법: 라벨 이름과 원본 테이블 이름을 대소문자 구분 없이 찾되, 앞뒤 글자가 영문, 숫자, `_` 가 아닐 때만 일치로 본다. `Order의`, `"Order"` 는 일치하고 `OrderLine` 은 일치하지 않는다.
  - 걸린 용어는 그 라벨을 `labels` 에 더하면 통과한다. 더하면 볼 수 있는 role이 줄어들 뿐 넓어지지 않는다. 오류 메시지가 더할 라벨을 알려 준다.
  - LLM 초안은 저장 전에 같은 대조로 빠진 라벨을 `labels` 에 자동으로 더한다.
  - 용어 키도 대조한다. 라벨 이름은 대소문자를 구분하고, 테이블 이름은 구분하지 않는다. `HAS` 같은 엣지 이름이 "has" 에 걸리지 않게 하기 위해서다.
- 라벨 `meaning` 도 같은 대조를 한다. 자기 자신과, 엣지면 양 끝 라벨만 이름을 쓸 수 있다. 그 라벨을 읽는 role이 모두 받기 때문이다. LLM 초안이나 컬럼 주석이 다른 라벨 이름을 쓰면 그 칸을 비워 둔다.

## 07. LLM 초안

- 새 옵션 `init --llm-describe`. 기존 `--llm-backend`, `--llm-model`, `--llm-samples` 를 그대로 쓴다. 샘플 값은 `--llm-samples` 를 줄 때만 보낸다.
- 두 단계로 부른다.
  1. 라벨 설명: 테이블을 묶어(묶음당 최대 30개) 한 번씩 부른다. 입력은 테이블과 컬럼 이름, 타입, 키, FK와 추론 관계, 기존 DB 주석(`COMMENT ON`)이 있으면 그것. 엣지 라벨은 원본 테이블(엣지의 `source.table`)과 같은 호출에서 설명을 받는다. 출력은 JSON schema로 강제한다.
  2. 용어: 1단계 결과 전체(라벨 이름, 설명, 속성)를 한 번 보내 용어 후보를 받는다. 라벨 수가 `NAMING_MAX_TABLES` 를 넘으면 FK로 연결된 묶음마다 부른다.
- DB 주석이 있는 컬럼은 LLM 대신 주석을 설명으로 쓴다. `by` 는 그 블록을 쓴 주체를 모두 적는다 (`comment`, `llm:<model>`, 둘 다면 `comment+llm:<model>`).
- LLM 응답에서 spec에 없는 라벨이나 속성을 가리키는 항목은 버리고 stderr로 알린다.
- 실패한 호출은 지금의 `ClaudeNamer` 와 같이 오류로 끝낸다. 부분 결과로 spec을 쓰지 않는다.

## 08. 다시 초안을 뽑을 때 (`init --from-spec`)

- `carry.py` 가 검토된 spec의 `meaning` 과 `terms` 를 새 초안으로 옮긴다. 라벨이 대응되면 `meaning` 을 그대로 가져오고, 사라진 속성의 설명은 버린다.
- `--llm-describe` 를 함께 주면 비어 있는 칸(`description`, `synonyms`, 속성별 설명 하나하나)만 LLM이 채운다. 이미 글이 있는 칸은 `by` 와 상관없이 덮어쓰지 않는다. 다시 쓰게 하려면 그 칸을 지운다. 그래서 출처를 칸마다 기록할 필요가 없다.
- 용어는 모든 `labels` 가 새 spec에 남아 있을 때만 옮긴다. 아니면 `dropped` 에 이름을 남긴다.
- 옮긴 용어는 LLM이 바꾸지 않는다. LLM에게 기존 용어의 키와 이름 목록을 주고 새 용어만 받는다. 키나 `name` 이 기존 용어와 같은 제안은 버린다.

## 09. diff와 승인

- `spec.diff` 가 라벨 `meaning` 변경을 `changed <label> meaning: description, synonyms, properties[amount]` 처럼 바뀐 칸 이름으로 보고한다.
- 용어는 `added term monthly_revenue labels=[Order]`, `removed term ...`, `changed term ... labels [Order] -> [Order, Customer]` 로 보고한다.
- 의미 변경은 접근을 넓히지 않으므로 `widens=False` 다. 다만 용어의 `labels` 가 줄어드는 변경은 그 용어를 볼 수 있는 role을 늘리므로 `widens=True` 로 표시한다.

## 10. 도구 변경

| 위치 | 변경 |
| --- | --- |
| MCP `labels` | 각 라벨에 `description`, `synonyms`, `property_descriptions` 를 싣는다 |
| MCP `terms` (새 도구) | `terms(g)` 결과. 두 저장소 모두 등록 |
| REST `GET /v1/terms` | 같은 결과 |
| CLI | `init --llm-describe`. `ontology` 하위 명령은 바꾸지 않는다 |
| dashboard | 바꾸지 않는다 |

## 11. 테스트

- 단위: spec 왕복, digest 불변(의미 없는 spec), 검증 오류, diff 보고, carry, LLM 응답 파싱(가짜 client).
- 단위: 용어 본문의 라벨 이름 대조 (`Order의` 일치, `OrderLine` 불일치, 테이블 이름 일치).
- DB (AGE와 plain PostgreSQL 두 저장소): `terms_for` 가 role별로 용어를 거르는지, `labels` 가 읽을 수 없는 라벨의 의미를 싣지 않는지, 라벨 grant를 회수한 뒤 용어가 사라지는지.
- 커버리지 80% 이상 유지.

## 12. 구현자에게 맡기는 것

- LLM 프롬프트 문구와 묶음 크기 조정.
- MCP 응답 키 이름의 세부 표기.
- 문서(README 3개 언어, guide, CHANGELOG) 문장.
