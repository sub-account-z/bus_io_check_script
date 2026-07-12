python3 io_name_check.py \
  --template sts_bus_template.json \
  --noc ../build_logic/sts_soc_top_wrap/sts_soc_top_wrap.v \
  --sys-root ../build_logic \
  --sys-pattern '*_*niu_sys_wrap/*niu_sys_wrap.v' \
  --report ./rpt/io_check_report.txt \
  --json-report ./rpt/io_check_report.json