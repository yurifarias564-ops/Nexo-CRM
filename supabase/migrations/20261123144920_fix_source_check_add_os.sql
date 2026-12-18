-- Registro fiel de uma migration que JÁ ESTÁ na produção (versão 20261123144920,
-- nome fix_source_check_add_os) e faltava no repositório. Conteúdo idêntico ao do
-- histórico da produção; mesma versão, para o histórico bater.
-- A coluna "source" (v1) de team_metrics aceita também os_count/os_value, como a
-- coluna nova "origin" (team_v2). A produção tem indicadores gravados assim; sem isto,
-- um banco montado só pelo repositório recusaria esses dados.
ALTER TABLE team_metrics DROP CONSTRAINT IF EXISTS team_metrics_source_check;
ALTER TABLE team_metrics ADD CONSTRAINT team_metrics_source_check
  CHECK (source = ANY (ARRAY['manual','calls','calls_answered','won_count','won_value','appointments','followups_sent','os_count','os_value']));
