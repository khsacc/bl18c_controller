---
sidebar_position: 2
title: 2. ソフトの立ち上げ
---

# ソフトの立ち上げ

左のPCで D > FPD User Data > Kagi > Hiroki_Pylab > bl18c_controller に移動し、
```bash
python main.py --details
```

--detailsオプションは動作には不要ですが、全てのオペレーションのログとりをするため、何か問題が起きた時に切り分けやすくなります。

実機なしで操作を確認する場合は、シミュレーションモードで起動します。

```bash
python main.py --debug
```

ステージ、Rad-icon、PACE5000、LakeShore 335、Keithley 2000がダミーで接続された状態で起動します。
PACE5000、LakeShore 335、Keithley 2000の接続チェックは最初からONになり、状態欄には `Simulation` と表示されます。
この3機器はチェックをOFFにしてからONに戻してもダミーへ再接続します。
PACE5000の圧力制御やLakeShore 335のヒーター出力そのものをONにする設定ではありません。
STARSやSlackには接続しません。
