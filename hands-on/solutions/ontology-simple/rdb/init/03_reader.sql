-- 인덱서와 검색기가 쓰는 읽기 전용 계정. 테이블 3개의 SELECT만 가짐.
-- 교육용 공개 데이터 전용이라 비밀번호를 고정값으로 둠.
CREATE ROLE drug_reader LOGIN PASSWORD 'safedrug';
GRANT CONNECT ON DATABASE safedrug TO drug_reader;
GRANT USAGE ON SCHEMA public TO drug_reader;
GRANT SELECT ON public.permit_info, public.safe_drug_list, public.ingredient TO drug_reader;
