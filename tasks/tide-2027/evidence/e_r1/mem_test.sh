#!/usr/bin/env bash
# 手順書の mem_gate / mem_watch を取り出し、作った /proc の値と、時間を進めるだけの sleep で判定を確かめる。引数: 手順書
set -u; PAGE_T=4096; T=$(mktemp -d); WORK=$T; PROC=$T/p; mkdir -p "$PROC/pressure"; WP_URL=wp; BASE=api; FAIL=0
awk '$0=="# block: setup"{on=1} on&&/^```/{exit} on' "$1" | awk '/^mem_now\(\)/{on=1} /^tide_only\(\)/{on=0} on' > "$T/f.sh"
getconf() { echo "$PAGE_T"; }
put() { printf 'MemAvailable: %d kB\nSwapTotal: 2097152 kB\nSwapFree: %d kB\n' $(($1*1024)) $(($2*1024)) > "$PROC/meminfo"; printf 'pswpin %d\npswpout %d\noom_kill %d\n' "$3" "${6:-5}" "$4" > "$PROC/vmstat"; printf 'some avg10=0.00 avg60=%s avg300=0.00 total=1\nfull avg10=0.00 avg60=9.00 avg300=0.00 total=1\n' "$5" > "$PROC/pressure/memory"; }
. "$T/f.sh"
sleep() { SECONDS=$((SECONDS+$1)); N=$((N+1)); step; }   # step: 回ごとに状態を変える
WP=200; API=0; curl() { case "$*" in *wp) printf '%s' "$WP";; *) return $API;; esac; }
step() { :; }
t() { local want=$1 name=$2; shift 2; N=0; local s=$SECONDS out; "$@" > "$T/out" 2>&1; local rc=$?; out=$(tail -1 "$T/out"); local el=$((SECONDS-s))
  if [ "$rc" = "${want%%:*}" ] && [[ "$out" == *"${want#*:}"* ]]; then echo "PASS $name → $out（${el} 秒）"; else echo "FAIL $name rc=$rc $out"; FAIL=1; fi; step() { :; }; WP=200; API=0; put 1076 787 10 0 0.00; }
put 1076 787 10 0 0.00; mem_now > "$WORK/mem_base"; echo "作業前の記録: $(cat "$WORK/mem_base")"
t "0:MEM GATE OK" "工程 1 本番の実測値" mem_gate 900 600
put 899 787 10 0 0; t "1:NG" "工程 1 空き 899" mem_gate 900 600
put 1076 599 10 0 0; t "1:NG" "工程 1 swap 空き 599" mem_gate 900 600
step() { put 1076 787 $((10+N)) 0 0; }; t "0:OK" "作業前 微量の swap 入出力が続く" mem_gate 900 600
step() { [ $N -ge 2 ] && put 1076 787 2569 0 0; }; t "0:OK" "作業前 15 秒で 2559 page" mem_gate 900 600
step() { [ $N -ge 2 ] && put 1076 787 2570 0 0; }; t "1:NG" "作業前 15 秒で 2560 page（10 MiB）" mem_gate 900 600
step() { [ $N -ge 2 ] && put 1076 787 11 0 0; }; t "0:OK" "工程 1 swap 入出力が 1 回だけ" mem_gate 900 600
put 799 787 10 0 0; t "1:NG" "工程 4 空き 799" mem_gate 800
put 670 787 10 0 0; t "0:MEM OK" "工程 10 空き 670 が 10 分" mem_watch 10
put 599 787 10 0 0; t "2:MEM HOLD" "空き 599: 完了としない" mem_watch 10
put 499 787 10 0 0; t "1:5 分継続" "空き 499 が続く" mem_watch 10
put 499 787 10 0 0; step() { [ $N = 20 ] && put 620 787 10 0 0; }; t "2:MEM HOLD" "空き 499 が 200 秒で回復" mem_watch 10
put 299 787 10 0 0; t "1:300 MiB 未満" "空き 299: すぐ中断" mem_watch 10
put 900 787 10 0 0; step() { [ $N = 3 ] && put 700 787 10 0 0; }; t "1:1 分で 200 MiB 低下" "急な低下: すぐ中断" mem_watch 10
step() { put 1076 587 10 0 0; }; t "1:200 MiB 増加" "swap 使用 +200" mem_watch 10
step() { put 1076 588 10 0 0; }; t "0:MEM OK" "swap 使用 +199" mem_watch 10
step() { put 1076 787 $((10+N)) 0 0; }; t "0:MEM OK" "微量の swap 入出力が続く（前回の中断と同じ形）" mem_watch 10
step() { put 1076 787 $((10+N*2560/6)) 0 0; }; t "1:10 MiB 以上が 60 秒継続" "60 秒で 2560 page（10 MiB）が続く" mem_watch 10
step() { put 1076 787 $((10+N*2559/6)) 0 0; }; t "0:MEM OK" "60 秒で 2559 page が続く" mem_watch 10
step() { put 1076 787 $((10+N*1280/6)) 0 0 $((5+N*1280/6)); }; t "1:10 MiB 以上が 60 秒継続" "in と out の合計で 10 MiB" mem_watch 10
step() { put 1076 787 10 0 0 $((5+N*2560/6)); }; t "1:10 MiB 以上が 60 秒継続" "out だけで 10 MiB" mem_watch 10
step() { [ $N -ge 10 ] && put 1076 787 90010 0 0; }; t "0:MEM OK" "大きな入出力が 1 回だけ（基準以上は 50 秒）" mem_watch 10
step() { put 1076 787 $((10 + (N>=10)*2560 + (N>=11)*2560)) 0 0; }; t "1:10 MiB 以上が 60 秒継続" "大きな入出力が 2 回続く（基準以上が 60 秒）" mem_watch 10
step() { put 1076 787 $((10 + (N>=10)*2560 + (N>=17)*2560)) 0 0; }; t "0:MEM OK" "基準以上が途切れて数え直す" mem_watch 10
PAGE=16384; step() { put 1076 787 $((10+N*640/6)) 0 0; }; t "1:10 MiB 以上が 60 秒継続" "page 16 KiB: 60 秒で 640 page" mem_watch 10
step() { put 1076 787 $((10+N*639/6)) 0 0; }; t "0:MEM OK" "page 16 KiB: 60 秒で 639 page" mem_watch 10; PAGE=4096
step() { put 1076 787 $((10+N/5)) 0 0; }; t "0:MEM OK" "swap 入出力が途切れる" mem_watch 10
put 1076 787 10 0 5.01; t "1:PSI" "PSI 5.01" mem_watch 10
put 1076 787 10 0 5.00; t "0:MEM OK" "PSI 5.00" mem_watch 10
put 1076 787 10 1 0; t "1:OOM" "OOM" mem_watch 10
step() { WP=000; }; t "1:WordPress" "WordPress の異常・5 秒超が続く" mem_watch 10
step() { [ $N = 1 ] && WP=502 || WP=200; }; t "0:MEM OK" "WordPress の失敗が 1 回だけ" mem_watch 10
step() { API=22; }; t "1:公開 API" "公開 API の異常が続く" mem_watch 10
rm "$WORK/mem_base"; t "1:作業前の記録が無い" "作業前の記録なし" mem_watch 1
unset -f sleep curl getconf; PROC=/proc; read -r a f u s o p <<< "$(mem_now)"; [ "$a" -gt 0 ] && [ -n "$p" ] && echo "PASS 実際の /proc を読める" || { echo "FAIL 実際の /proc"; FAIL=1; }
exit $FAIL
