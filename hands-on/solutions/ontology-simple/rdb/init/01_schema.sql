-- 안전상비의약품 정형 테이블 3개. docs/의 CSV 3개와 칸 순서가 같음.
-- 세 테이블은 품목기준코드(item_seq)로 이어짐.

CREATE TABLE public.permit_info (
    item_seq      varchar(9)  PRIMARY KEY,   -- 품목기준코드
    product_name  text        NOT NULL,      -- 제품명
    company_name  text        NOT NULL,      -- 업체명
    drug_class    text        NOT NULL,      -- 전문일반(전문의약품, 일반의약품)
    permit_date   date        NOT NULL,      -- 허가일
    appearance    text,                      -- 성상
    cancel_type   text,                      -- 취소취하구분(취하, 폐업). 빈칸은 허가 유지
    cancel_date   date                       -- 취소취하일자
);

CREATE TABLE public.safe_drug_list (
    list_no       integer     PRIMARY KEY,   -- 순번
    product_name  text        NOT NULL,      -- 제품명
    company_name  text        NOT NULL,      -- 업체명
    shelf_life    text,                      -- 유효기간
    storage       text,                      -- 저장방법
    item_seq      varchar(9)  NOT NULL UNIQUE
                  REFERENCES public.permit_info (item_seq)  -- 품목기준코드
);

CREATE TABLE public.ingredient (
    item_seq         varchar(9) NOT NULL REFERENCES public.permit_info (item_seq),  -- 품목기준코드
    product_name     text       NOT NULL,    -- 제품명
    seq              integer    NOT NULL,    -- 순번(품목 안에서)
    ingredient_name  text       NOT NULL,    -- 성분명
    amount           numeric,                -- 분량
    unit             text,                   -- 단위
    base_amount      text,                   -- 기준량
    PRIMARY KEY (item_seq, seq)
);

COMMENT ON TABLE public.permit_info    IS '의약품 허가정보(의약품안전나라 공개 정보, 13품목)';
COMMENT ON TABLE public.safe_drug_list IS '안전상비의약품 목록(의약품안전나라 안전상비약 목록, 13품목)';
COMMENT ON TABLE public.ingredient     IS '품목별 유효성분(의약품안전나라 허가정보의 원료약품 및 분량)';

COMMENT ON COLUMN public.permit_info.item_seq    IS '품목기준코드. 9자리';
COMMENT ON COLUMN public.permit_info.cancel_type IS '취소취하구분. NULL이면 허가 유지';
COMMENT ON COLUMN public.safe_drug_list.item_seq IS '품목기준코드. permit_info를 가리킴';
COMMENT ON COLUMN public.ingredient.item_seq     IS '품목기준코드. permit_info를 가리킴';
