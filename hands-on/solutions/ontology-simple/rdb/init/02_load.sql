-- docs/의 CSV 3개를 적재함(컨테이너 안 경로 /docs). 첫 줄 머리글은 HEADER로 건너뜀(BOM도 머리글 줄에만 있음).
-- 빈칸은 NULL로 들어감(CSV 형식의 기본 동작).
-- 외래 키 때문에 허가정보를 먼저 적재함.

COPY public.permit_info (item_seq, product_name, company_name, drug_class, permit_date, appearance, cancel_type, cancel_date)
    FROM '/docs/permit_info.csv' WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');

COPY public.safe_drug_list (list_no, product_name, company_name, shelf_life, storage, item_seq)
    FROM '/docs/safe_drug_list.csv' WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');

COPY public.ingredient (item_seq, product_name, seq, ingredient_name, amount, unit, base_amount)
    FROM '/docs/ingredients.csv' WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');

-- 적재 건수 확인(초기화 로그에 남음): 13, 13, 53이어야 함
DO $$
DECLARE n_permit int; n_list int; n_ingr int;
BEGIN
    SELECT count(*) INTO n_permit FROM public.permit_info;
    SELECT count(*) INTO n_list   FROM public.safe_drug_list;
    SELECT count(*) INTO n_ingr   FROM public.ingredient;
    RAISE NOTICE '적재 건수: permit_info %, safe_drug_list %, ingredient %', n_permit, n_list, n_ingr;
    IF n_permit <> 13 OR n_list <> 13 OR n_ingr <> 53 THEN
        RAISE EXCEPTION '적재 건수가 예상(13, 13, 53)과 다름';
    END IF;
END $$;
