-- NULL follows the user's browser/device; named IANA zones handle DST.
ALTER TABLE public.users ADD COLUMN IF NOT EXISTS display_timezone text;
