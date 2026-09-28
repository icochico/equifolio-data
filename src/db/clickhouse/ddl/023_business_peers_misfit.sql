-- 1 on every row of a symbol whose SIC code misdescribes its business (see
-- business_peers.code_disagrees): SpaceX files as software. Such a company is
-- kept out of OTHER companies' same-industry tier — it is not Microsoft's peer
-- because it shares a registration code with it.
ALTER TABLE business_peers ADD COLUMN IF NOT EXISTS code_misfit UInt8 DEFAULT 0;
