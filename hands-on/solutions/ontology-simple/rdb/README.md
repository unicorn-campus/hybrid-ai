# 안전상비의약품 정형 DB (PostgreSQL)

`docs/`의 CSV 3개를 PostgreSQL 테이블 3개로 올리는 예제 전용 DB임.  
공통 DB(`backing-services/rdb`, 5432)와 함께 띄울 수 있게 포트를 5433으로 둠.

## 띄우기와 다시 적재

`ontology-simple` 폴더에서 실행함.

```powershell
docker compose -f rdb/compose.yml up -d
```

- 처음 띄울 때 `init/`의 SQL이 번호 순서대로 한 번만 돎(볼륨이 비어 있을 때만)
- CSV를 고친 뒤 다시 적재하려면 볼륨까지 지우고 다시 띄움

```powershell
docker compose -f rdb/compose.yml down -v
```

## 초기화 순서

| 파일 | 하는 일 |
|------|---------|
| `init/01_schema.sql` | 테이블 3개와 키 생성. 세 테이블은 품목기준코드(`item_seq`)로 이어짐 |
| `init/02_load.sql` | `/docs`(= `docs/` 읽기 전용 마운트)의 CSV를 `COPY`로 적재. 건수가 13, 13, 53이 아니면 초기화 실패 |
| `init/03_reader.sql` | 읽기 전용 계정 `drug_reader` 생성. 테이블 3개의 SELECT만 허용 |

## 테이블

| 테이블 | 원본 CSV | 행 수 | 키 |
|--------|----------|------:|----|
| `permit_info` | `permit_info.csv` | 13 | `item_seq` |
| `safe_drug_list` | `safe_drug_list.csv` | 13 | `list_no`, `item_seq`(유일, `permit_info` 참조) |
| `ingredient` | `ingredients.csv` | 53 | (`item_seq`, `seq`), `item_seq`는 `permit_info` 참조 |

## 접속 정보(교육용 공개 데이터 전용 고정값)

| 용도 | 계정 | 접속 |
|------|------|------|
| 관리(테이블 소유자) | `safedrug` / `safedrug` | `localhost:5433/safedrug` |
| 인덱서와 검색기(읽기 전용) | `drug_reader` / `safedrug` | `localhost:5433/safedrug` |

## 적재 확인 결과(2026-12-01)

- 초기화 로그: `COPY 13`, `COPY 13`, `COPY 53`과 「적재 건수: permit_info 13, safe_drug_list 13, ingredient 53」
- `drug_reader`로 조회 가능, `DELETE`는 「permission denied」로 거부됨
- 목록 13품목 가운데 4품목(순번 5, 6, 8, 9)이 허가정보에서 취하 또는 폐업으로 나옴
- 아세트아미노펜 표기 3가지: 「아세트아미노펜」 3행, 「아세트아미노펜 과립」 2행, 「아세트아미노펜 (미분화)」 1행
