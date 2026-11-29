-------------------------- MODULE AgentBoxSession --------------------------
(***************************************************************************)
(* Agent Box の、1つのセッションの状態管理のモデル。                       *)
(*                                                                         *)
(* 登場するもの                                                            *)
(*   利用者      : 指示を送る。                                            *)
(*   管理        : 受信箱 inQ を先頭から1件ずつ処理する。指示を指示の      *)
(*                 待ち行列 sQ に入れ、必要なら EC2 を作成、起動する。     *)
(*   見回り      : 定期的に、必要なら EC2 を作成、起動する。               *)
(*   EC2         : none / pending / running / stopping / stopped。         *)
(*   エージェント: sQ から指示を受け取り、ディスク上の記録簿 journal に    *)
(*                 書いてから処理する。自分の状態を pub に知らせる。       *)
(*                 待機のまま決めた時間が過ぎたら、自分で停止する。        *)
(*                                                                         *)
(* 役割の分担                                                              *)
(*   眠るのはエージェント自身。起こすのは管理と見回り。                    *)
(*   セッションを消すのは管理。そのときだけ、管理が EC2 を終了させる。     *)
(*                                                                         *)
(* モデルに含めた故障                                                      *)
(*   - 管理の処理が、どの段階でも異常終了する (同じ件を最初からやり直す)。 *)
(*   - やり直しにより、同じ指示が sQ に重複して入る。待ち行列による        *)
(*     重複の排除は、効く場合と効かない場合の両方を含める。                *)
(*   - EC2 が、稼働中に突然止まる (外からの強制的な停止を含む)。           *)
(*   - 管理と見回りが読んだ状態が、使う時点で古い。                        *)
(*                                                                         *)
(* 真偽値の定数は、機構をわざと壊した版を作るためのもの。                  *)
(* TickInQueue 以外をすべて TRUE にしたものが、提案する機構。              *)
(* TickInQueue は、TRUE でも FALSE でも性質が成り立つ。                    *)
(***************************************************************************)
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS
  Events,          \* 指示の識別子の集合
  NoEvent,         \* 「指示なし」を表す値
  MaxCtlCrash,     \* 管理の異常終了の回数の上限
  MaxFail,         \* EC2 の突然の停止の回数の上限
  IdemStamp,       \* TRUE: 記録済みの指示は、送信と記録をやり直さない
  JournalFirst,    \* TRUE: 記録簿に書いてから、待ち行列から消す
  AgentDedup,      \* TRUE: 記録簿にある指示は、もう一度処理しない
  PubBeforeSleep,  \* TRUE: 最新の状態を知らせてから眠る
  TickInQueue,     \* TRUE: 見回りも管理の受信箱を通す / FALSE: 並行して動く
  MaxDelete,       \* 削除の件の数の上限。0 にすると、削除のないモデルになる
  DelWaitGone,     \* TRUE: EC2 が消えたことを確かめてから、待ち行列と記録を消す
  DelQueue         \* TRUE: 削除で、指示の待ち行列を消す

VARIABLES
  posted,      \* 受け付けた指示の集合
  inQ,         \* 管理の受信箱 (先頭から順に処理)
  ctlPc,       \* 管理の処理の段階
  ctlView,     \* 管理が読んだ EC2 とエージェントの状態 (古くなりうる)
  ctlCrashes,
  lastSent,    \* 管理が記録した、最後に送った指示の通し番号
  lastSentId,  \* 管理が記録した、最後に送った指示の識別子
  sQ,          \* 指示の待ち行列
  sent,        \* sQ に一度でも入れた指示の集合 (重複の排除の表現に使う)
  ec2,
  fails,
  agPc,        \* エージェントの中継の処理の段階 (メモリー上)
  agMsg,       \* 中継の処理が手に持っている指示 (メモリー上)
  finished,    \* Claude が処理を終え、まだ記録簿に書いていない指示 (メモリー上)
  sawEmpty,    \* 起動後、待ち行列が空であることを確かめたか (メモリー上)
  journal,     \* 記録簿 (ディスク上): none / recv / done
  recvSeq,     \* 記録簿に書いた指示の通し番号の最大値 (ディスク上)
  idleExp,     \* 待機のまま決めた時間が過ぎたか
  pub,         \* エージェントが知らせた自分の状態
  doneCount,   \* 指示ごとの、処理を終えた回数 (検証用)
  tkPc,        \* 見回りの処理の段階 (TickInQueue = FALSE のときだけ使う)
  tkView,
  deleting,    \* 管理の記録にある、削除中の印
  delCount,    \* 利用者が出した削除の件の数
  doomed,      \* 削除の件より前に受け付けた指示の集合 (検証用)
  delDone,     \* 削除が終わったことがあるか (検証用)
  leak         \* 削除が終わった時点で、EC2 が残っていたことがあるか (検証用)

vars == << posted, inQ, ctlPc, ctlView, ctlCrashes, lastSent, lastSentId, sQ,
           sent, ec2, fails, agPc, agMsg, finished, sawEmpty, journal, recvSeq, idleExp,
           pub, doneCount, tkPc, tkView, deleting, delCount, doomed, delDone, leak >>

ctlVars == << ctlPc, ctlView, ctlCrashes, lastSent, lastSentId >>
agVolatile == << agPc, agMsg, finished, sawEmpty >>
agDurable == << journal, recvSeq >>
tkVars == << tkPc, tkView >>
delVars == << deleting, delCount, doomed, delDone, leak >>
ghostDel == << delCount, doomed, delDone, leak >>

NoMsg == [id |-> NoEvent, seq |-> 0]
Max(a, b) == IF a >= b THEN a ELSE b
NoStatus == [recv |-> 0, busy |-> FALSE]

Busy == \E e \in Events : journal[e] = "recv"
Snapshot == [recv |-> recvSeq, busy |-> Busy]

Init ==
  /\ posted = {}
  /\ inQ = << >>
  /\ ctlPc = "idle"
  /\ ctlView = [ec2 |-> "none", pub |-> NoStatus]
  /\ ctlCrashes = 0
  /\ lastSent = 0
  /\ lastSentId = NoEvent
  /\ sQ = << >>
  /\ sent = {}
  /\ ec2 = "none"
  /\ fails = 0
  /\ agPc = "idle"
  /\ agMsg = NoMsg
  /\ finished = {}
  /\ sawEmpty = FALSE
  /\ journal = [e \in Events |-> "none"]
  /\ recvSeq = 0
  /\ idleExp = FALSE
  /\ pub = NoStatus
  /\ doneCount = [e \in Events |-> 0]
  /\ tkPc = "idle"
  /\ tkView = [ec2 |-> "none", pub |-> NoStatus, ls |-> 0]
  /\ deleting = FALSE
  /\ delCount = 0
  /\ doomed = {}
  /\ delDone = FALSE
  /\ leak = FALSE

-----------------------------------------------------------------------------
(* 利用者 *)

Post(e) ==
  /\ e \notin posted
  /\ posted' = posted \cup {e}
  /\ inQ' = Append(inQ, [type |-> "inst", id |-> e])
  /\ UNCHANGED << sent, ctlVars, sQ, ec2, fails, agVolatile, agDurable, idleExp,
                  pub, doneCount, tkVars, delVars >>

(* 削除の件。受信箱の順番で、これより前の指示は、捨ててよいものになる。 *)
DelPost ==
  /\ delCount < MaxDelete
  /\ delCount' = delCount + 1
  /\ doomed' = posted
  /\ inQ' = Append(inQ, [type |-> "del", id |-> NoEvent])
  /\ UNCHANGED << sent, posted, ctlVars, sQ, ec2, fails, agVolatile, agDurable, idleExp,
                  pub, doneCount, tkVars, deleting, delDone, leak >>

-----------------------------------------------------------------------------
(* 起こす規則。v は読んだ時点の状態、ls は最後に送った通し番号。           *)
(* まだ受け取られていない指示があるか、やりかけの作業があれば、起こす。    *)
(* EC2 の操作は、実際の状態が合わなければ何も起こさない。                  *)

Wake(v, ls) ==
  LET pend == ls > v.pub.recv
  IN  IF v.ec2 = "none" /\ pend /\ ec2 = "none"
        THEN ec2' = "pending"
      ELSE IF v.ec2 = "stopped" /\ (pend \/ v.pub.busy) /\ ec2 = "stopped"
        THEN ec2' = "pending"
      ELSE UNCHANGED ec2

-----------------------------------------------------------------------------
(* 管理: 受信箱の先頭の1件を、送信、記録、読み取り、実行の順に処理する。   *)
(* 途中で異常終了すると、同じ件を最初からやり直す。                        *)

CtlBegin ==
  /\ ctlPc = "idle"
  /\ inQ # << >>
  /\ ctlPc' = IF Head(inQ).type = "del" THEN "mark"
              ELSE IF deleting THEN "read"
              ELSE IF Head(inQ).type = "inst" THEN "send"
              ELSE "read"
  /\ UNCHANGED << sent, posted, inQ, ctlView, ctlCrashes, lastSent, lastSentId, sQ,
                  ec2, fails, agVolatile, agDurable, idleExp, pub, doneCount,
                  tkVars, delVars >>

CtlSend ==
  /\ ctlPc = "send"
  /\ LET e == Head(inQ).id
     IN  IF IdemStamp /\ lastSentId = e
           THEN /\ ctlPc' = "read"
                /\ UNCHANGED << sQ, sent >>
           ELSE /\ \/ sQ' = Append(sQ, [id |-> e, seq |-> lastSent + 1])
                   \/ (e \in sent /\ UNCHANGED sQ)
                /\ sent' = sent \cup {e}
                /\ ctlPc' = "stamp"
  /\ UNCHANGED << posted, inQ, ctlView, ctlCrashes, lastSent, lastSentId, ec2,
                  fails, agVolatile, agDurable, idleExp, pub, doneCount, tkVars, delVars >>

CtlStamp ==
  /\ ctlPc = "stamp"
  /\ lastSent' = lastSent + 1
  /\ lastSentId' = Head(inQ).id
  /\ ctlPc' = "read"
  /\ UNCHANGED << sent, posted, inQ, ctlView, ctlCrashes, sQ, ec2, fails, agVolatile,
                  agDurable, idleExp, pub, doneCount, tkVars, delVars >>

CtlRead ==
  /\ ctlPc = "read"
  /\ ctlView' = [ec2 |-> ec2, pub |-> pub]
  /\ ctlPc' = "act"
  /\ UNCHANGED << sent, posted, inQ, ctlCrashes, lastSent, lastSentId, sQ, ec2, fails,
                  agVolatile, agDurable, idleExp, pub, doneCount, tkVars, delVars >>

CtlAct ==
  /\ ctlPc = "act"
  /\ ~deleting
  /\ Wake(ctlView, lastSent)
  /\ inQ' = Tail(inQ)
  /\ ctlPc' = "idle"
  /\ UNCHANGED << sent, posted, ctlView, ctlCrashes, lastSent, lastSentId, sQ, fails,
                  agVolatile, agDurable, idleExp, pub, doneCount, tkVars, delVars >>

(* 削除。印を書く、EC2 を終了させる、EC2 が消えたことを確かめる、        *)
(* 待ち行列を消す、記録を消す、の順に進める。                              *)
(* 印がある間は、どの件が来ても、起こさずに削除を進める。                  *)
(* EC2 が消えるまで、削除の件と見回りの件は終わらせ、次の見回りに任せる。  *)
(* 指示の件は受信箱に残し、削除が終わってから、新しいセッションとして      *)
(* 処理する。                                                              *)

CtlMark ==
  /\ ctlPc = "mark"
  /\ deleting' = TRUE
  /\ ctlPc' = "read"
  /\ UNCHANGED << sent, posted, inQ, ctlView, ctlCrashes, lastSent, lastSentId, sQ, ec2,
                  fails, agVolatile, agDurable, idleExp, pub, doneCount, tkVars, ghostDel >>

(* 終了の途中でも、稼働中だった EC2 のエージェントは動き続ける (dying)。 *)
Terminate ==
  ec2' = IF ec2 = "running" THEN "dying"
         ELSE IF ec2 \in {"pending", "stopping", "stopped"} THEN "terminating"
         ELSE ec2

CtlPurge ==
  /\ ctlPc = "act"
  /\ deleting
  /\ IF ctlView.ec2 = "none"
       THEN /\ ctlPc' = "dropq"
            /\ UNCHANGED << ec2, inQ >>
       ELSE /\ Terminate
            /\ IF DelWaitGone
                 THEN /\ ctlPc' = "idle"
                      /\ inQ' = IF Head(inQ).type = "inst" THEN inQ ELSE Tail(inQ)
                 ELSE /\ ctlPc' = "dropq"
                      /\ UNCHANGED inQ
  /\ UNCHANGED << sent, posted, ctlView, ctlCrashes, lastSent, lastSentId, sQ, fails,
                  agVolatile, agDurable, idleExp, pub, doneCount, tkVars, delVars >>

CtlDropQueue ==
  /\ ctlPc = "dropq"
  /\ sQ' = IF DelQueue THEN << >> ELSE sQ
  /\ ctlPc' = "droprec"
  /\ UNCHANGED << sent, posted, inQ, ctlView, ctlCrashes, lastSent, lastSentId, ec2, fails,
                  agVolatile, agDurable, idleExp, pub, doneCount, tkVars, delVars >>

CtlDropRecord ==
  /\ ctlPc = "droprec"
  /\ lastSent' = 0
  /\ lastSentId' = NoEvent
  /\ deleting' = FALSE
  /\ delDone' = TRUE
  /\ leak' = (leak \/ ec2 # "none")
  /\ ctlPc' = IF Head(inQ).type = "inst" THEN "idle" ELSE "pop"
  /\ UNCHANGED << sent, posted, inQ, ctlView, ctlCrashes, sQ, ec2, fails, agVolatile,
                  agDurable, idleExp, pub, doneCount, tkVars, delCount, doomed >>

(* 記録を消した後、件を受信箱から消す前に異常終了すると、同じ件がもう一度届く。 *)
CtlPop ==
  /\ ctlPc = "pop"
  /\ inQ' = Tail(inQ)
  /\ ctlPc' = "idle"
  /\ UNCHANGED << sent, posted, ctlView, ctlCrashes, lastSent, lastSentId, sQ, ec2, fails,
                  agVolatile, agDurable, idleExp, pub, doneCount, tkVars, delVars >>

CtlCrash ==
  /\ ctlPc # "idle"
  /\ ctlCrashes < MaxCtlCrash
  /\ ctlPc' = "idle"
  /\ ctlCrashes' = ctlCrashes + 1
  /\ UNCHANGED << sent, posted, inQ, ctlView, lastSent, lastSentId, sQ, ec2, fails,
                  agVolatile, agDurable, idleExp, pub, doneCount, tkVars, delVars >>

-----------------------------------------------------------------------------
(* 見回り。TickInQueue = TRUE では、管理の受信箱に見回りの件を入れる。     *)
(* FALSE では、管理と並行して、読み取りと実行を行う。                      *)

TickPost ==
  /\ TickInQueue
  /\ \A i \in 1..Len(inQ) : inQ[i].type # "tick"
  /\ inQ' = Append(inQ, [type |-> "tick", id |-> NoEvent])
  /\ UNCHANGED << sent, posted, ctlVars, sQ, ec2, fails, agVolatile, agDurable,
                  idleExp, pub, doneCount, tkVars, delVars >>

TkRead ==
  /\ ~TickInQueue
  /\ tkPc = "idle"
  /\ tkView' = [ec2 |-> ec2, pub |-> pub, ls |-> lastSent]
  /\ tkPc' = "act"
  /\ UNCHANGED << sent, posted, inQ, ctlVars, sQ, ec2, fails, agVolatile, agDurable,
                  idleExp, pub, doneCount, delVars >>

TkAct ==
  /\ ~TickInQueue
  /\ tkPc = "act"
  /\ Wake(tkView, tkView.ls)
  /\ tkPc' = "idle"
  /\ UNCHANGED << sent, posted, inQ, ctlVars, sQ, fails, agVolatile, agDurable,
                  idleExp, pub, doneCount, tkView, delVars >>

-----------------------------------------------------------------------------
(* EC2 *)

Ec2Up ==
  /\ ec2 = "pending"
  /\ ec2' = "running"
  /\ idleExp' = FALSE
  /\ sawEmpty' = FALSE
  /\ UNCHANGED << sent, posted, inQ, ctlVars, sQ, fails, agPc, agMsg, finished,
                  agDurable, pub, doneCount, tkVars, delVars >>

Ec2Down ==
  /\ ec2 = "stopping"
  /\ ec2' = "stopped"
  /\ UNCHANGED << sent, posted, inQ, ctlVars, sQ, fails, agVolatile, agDurable,
                  idleExp, pub, doneCount, tkVars, delVars >>

(* 終了が済む。ディスクも、EC2 の目印も消える。 *)
Ec2Gone ==
  /\ ec2 \in {"dying", "terminating"}
  /\ ec2' = "none"
  /\ agPc' = "idle"
  /\ agMsg' = NoMsg
  /\ finished' = {}
  /\ sawEmpty' = FALSE
  /\ journal' = [e \in Events |-> "none"]
  /\ recvSeq' = 0
  /\ idleExp' = FALSE
  /\ pub' = NoStatus
  /\ UNCHANGED << sent, posted, inQ, ctlVars, sQ, fails, doneCount, tkVars, delVars >>

(* 突然の停止。メモリー上の内容は失われ、ディスク上の内容は残る。 *)
Ec2Fail ==
  /\ ec2 = "running"
  /\ fails < MaxFail
  /\ ec2' = "stopped"
  /\ fails' = fails + 1
  /\ agPc' = "idle"
  /\ agMsg' = NoMsg
  /\ finished' = {}
  /\ sawEmpty' = FALSE
  /\ UNCHANGED << sent, posted, inQ, ctlVars, sQ, agDurable, idleExp, pub, doneCount,
                  tkVars, delVars >>

-----------------------------------------------------------------------------
(* エージェント。EC2 が running の間と、外から終了させられている途中 (dying) に動く。 *)

AgentUp == ec2 \in {"running", "dying"}

AgRecv ==
  /\ AgentUp
  /\ agPc = "idle"
  /\ sQ # << >>
  /\ agMsg' = Head(sQ)
  /\ agPc' = IF JournalFirst THEN "journal" ELSE "delete"
  /\ sawEmpty' = FALSE
  /\ UNCHANGED << sent, posted, inQ, ctlVars, sQ, ec2, fails, finished, agDurable,
                  idleExp, pub, doneCount, tkVars, delVars >>

AgJournal ==
  /\ AgentUp
  /\ agPc = "journal"
  /\ LET fresh == (journal[agMsg.id] = "none") \/ ~AgentDedup
     IN  /\ journal' = IF fresh THEN [journal EXCEPT ![agMsg.id] = "recv"] ELSE journal
         /\ idleExp' = IF fresh THEN FALSE ELSE idleExp
  /\ recvSeq' = Max(recvSeq, agMsg.seq)
  /\ agPc' = IF JournalFirst THEN "delete" ELSE "idle"
  /\ UNCHANGED << sent, posted, inQ, ctlVars, sQ, ec2, fails, agMsg, finished, sawEmpty,
                  pub, doneCount, tkVars, delVars >>

(* 消すのは、受け取ったその1件。待ち行列が作り直されていれば、何も消えない。 *)
AgDelete ==
  /\ AgentUp
  /\ agPc = "delete"
  /\ sQ' = IF sQ # << >> /\ Head(sQ) = agMsg THEN Tail(sQ) ELSE sQ
  /\ agPc' = IF JournalFirst THEN "idle" ELSE "journal"
  /\ UNCHANGED << sent, posted, inQ, ctlVars, ec2, fails, agMsg, finished, sawEmpty,
                  agDurable, idleExp, pub, doneCount, tkVars, delVars >>

ClaudeFinish(e) ==
  /\ AgentUp
  /\ journal[e] = "recv"
  /\ e \notin finished
  /\ doneCount[e] < 3
  /\ finished' = finished \cup {e}
  /\ doneCount' = [doneCount EXCEPT ![e] = @ + 1]
  /\ UNCHANGED << sent, posted, inQ, ctlVars, sQ, ec2, fails, agPc, agMsg, sawEmpty,
                  agDurable, idleExp, pub, tkVars, delVars >>

AgMarkDone(e) ==
  /\ AgentUp
  /\ e \in finished
  /\ journal' = [journal EXCEPT ![e] = "done"]
  /\ finished' = finished \ {e}
  /\ UNCHANGED << sent, posted, inQ, ctlVars, sQ, ec2, fails, agPc, agMsg, sawEmpty,
                  recvSeq, idleExp, pub, doneCount, tkVars, delVars >>

IdleTimeout ==
  /\ AgentUp
  /\ ~idleExp
  /\ ~Busy
  /\ idleExp' = TRUE
  /\ UNCHANGED << sent, posted, inQ, ctlVars, sQ, ec2, fails, agVolatile, agDurable,
                  pub, doneCount, tkVars, delVars >>

AgPublish ==
  /\ AgentUp
  /\ pub # Snapshot
  /\ pub' = Snapshot
  /\ UNCHANGED << sent, posted, inQ, ctlVars, sQ, ec2, fails, agVolatile, agDurable,
                  idleExp, doneCount, tkVars, delVars >>

(* 受け取りを試みて、待ち行列が空であることを確かめる。 *)
AgPollEmpty ==
  /\ AgentUp
  /\ agPc = "idle"
  /\ sQ = << >>
  /\ ~sawEmpty
  /\ sawEmpty' = TRUE
  /\ UNCHANGED << sent, posted, inQ, ctlVars, sQ, ec2, fails, agPc, agMsg, finished,
                  agDurable, idleExp, pub, doneCount, tkVars, delVars >>

(* 眠る。待ち行列が空であることを確かめた後で、指示を手に持っておらず、    *)
(* やりかけの作業もないときに、受け取りをやめて、自分で停止する。          *)
(* 確かめた後に届いた指示は待ち行列に残り、管理か見回りが起こす。          *)
AgSleep ==
  /\ ec2 = "running"
  /\ idleExp
  /\ sawEmpty
  /\ agPc = "idle"
  /\ ~Busy
  /\ finished = {}
  /\ PubBeforeSleep => (pub = Snapshot)
  /\ ec2' = "stopping"
  /\ UNCHANGED << sent, posted, inQ, ctlVars, sQ, fails, agVolatile, agDurable,
                  idleExp, pub, doneCount, tkVars, delVars >>

-----------------------------------------------------------------------------

Next ==
  \/ \E e \in Events : Post(e)
  \/ DelPost
  \/ CtlBegin \/ CtlSend \/ CtlStamp \/ CtlRead \/ CtlAct \/ CtlCrash
  \/ CtlMark \/ CtlPurge \/ CtlDropQueue \/ CtlDropRecord \/ CtlPop
  \/ TickPost \/ TkRead \/ TkAct
  \/ Ec2Up \/ Ec2Down \/ Ec2Fail \/ Ec2Gone
  \/ AgRecv \/ AgJournal \/ AgDelete
  \/ \E e \in Events : ClaudeFinish(e)
  \/ \E e \in Events : AgMarkDone(e)
  \/ AgPollEmpty \/ IdleTimeout \/ AgPublish \/ AgSleep

(* 公平性: 故障と利用者の投稿を除き、実行できる処理はいずれ実行される。 *)
Fairness ==
  /\ WF_vars(CtlBegin) /\ WF_vars(CtlSend) /\ WF_vars(CtlStamp)
  /\ WF_vars(CtlRead) /\ WF_vars(CtlAct)
  /\ WF_vars(CtlMark) /\ WF_vars(CtlPurge) /\ WF_vars(CtlDropQueue)
  /\ WF_vars(CtlDropRecord) /\ WF_vars(CtlPop)
  /\ WF_vars(TickPost) /\ WF_vars(TkRead) /\ WF_vars(TkAct)
  /\ WF_vars(Ec2Up) /\ WF_vars(Ec2Down) /\ WF_vars(Ec2Gone)
  /\ WF_vars(AgRecv) /\ WF_vars(AgJournal) /\ WF_vars(AgDelete)
  /\ WF_vars(\E e \in Events : ClaudeFinish(e))
  /\ WF_vars(\E e \in Events : AgMarkDone(e))
  /\ WF_vars(IdleTimeout)
  /\ WF_vars(AgPublish)
  /\ WF_vars(AgPollEmpty)
  /\ WF_vars(AgSleep)

Spec == Init /\ [][Next]_vars /\ Fairness

-----------------------------------------------------------------------------
(* 確かめる性質 *)

InInQ(e) == \E i \in 1..Len(inQ) : inQ[i].type = "inst" /\ inQ[i].id = e
InSQ(e)  == \E i \in 1..Len(sQ) : sQ[i].id = e

(* 安全性1: 受け付けた指示は、失われない。                                 *)
(* 受信箱、指示の待ち行列、中継の処理の手元、記録簿のどこかに必ずある。    *)
(* 削除の件より前に受け付けた指示は、捨ててよい。                          *)
NoLoss ==
  \A e \in posted \ doomed :
    InInQ(e) \/ InSQ(e) \/ (agPc # "idle" /\ agMsg.id = e) \/ journal[e] # "none"

(* 安全性2: やりかけの作業があるまま、自分から眠らない。 *)
SafeSleep == (ec2 = "stopping") => (~Busy /\ finished = {} /\ agPc = "idle")

(* 安全性3: 指示の重複した配送では、処理が繰り返されない。                 *)
(* 処理が繰り返されうるのは、EC2 が突然止まった場合だけ。                  *)
AtMostOnce == \A e \in Events : doneCount[e] <= 1 + fails

(* 安全性4: 削除が終わった後に、削除の前の指示が残っていない。 *)
CleanDelete ==
  delDone => \A e \in doomed :
    ~InInQ(e) /\ ~InSQ(e) /\ agMsg.id # e /\ journal[e] = "none"

(* 安全性5: 削除が終わった時点で、EC2 が残っていない。 *)
NoLeak == ~leak

(* 活性1: 受け付けた指示は、削除されない限り、いずれ必ず処理を終える。 *)
EventuallyDone ==
  \A e \in Events : (e \in posted) ~> (journal[e] = "done" \/ e \in doomed)

(* 活性3: 削除は、いずれ終わる。 *)
DeleteCompletes == (delCount > 0) ~> delDone

(* 活性2: いずれ停止し、そのまま停止し続ける。 *)
EventuallySleeps == <>[](ec2 \in {"none", "stopped"})

=============================================================================
