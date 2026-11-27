"""日計表の送信済み売り場の上書き防止（#210）。

2026-11-20 サクラステージ25Fで、売り場を間違えた人の日計表を正しい担当の送信が黙って上書きした。
同じ日付×売り場は「最初に送ったアカウント本人」だけが送り直せるようにし、上書きする前の中身は控えに残す。
管理者の修正画面はこの判定を通さない。
"""
from dataclasses import dataclass

from django.forms.models import model_to_dict
from django.utils import timezone

from lunchnetsale.utils import is_report_owner
from sales.models import DailyReportOverwrite

MINE = "mine"
OTHER = "other"
CONFIRMED = "confirmed"


@dataclass(frozen=True)
class SentStatus:
    kind: str
    sender: str
    at: str  # 例 "12:34"。日付は画面で選んでいるので時刻だけ出す
    sent_at: object = None  # 画面のJSが「一時保存より後に送信が届いたか」を比べる用

    @property
    def blocked(self):
        return self.kind != MINE

    # 画面の警告は「結論」と「だれ・いつ」の2行に分ける。1行にするとスマホ幅で折り返すため
    @property
    def title(self):
        return "送信すると上書き" if self.kind == MINE else "送信不可"

    @property
    def detail(self):
        if self.kind == CONFIRMED:
            return "集計済み"
        when = f"（{self.at}）" if self.at else ""
        who = "" if self.kind == MINE else f"{self.sender}さんが"
        return f"{who}送信済み{when}"

    @property
    def refusal(self):
        if self.kind == CONFIRMED:
            return "この日付・販売所は集計済みのため送信不可"
        when = f"（{self.at}）" if self.at else ""
        return f"この日付・販売所は{self.sender}さんが送信済み{when}のため送信不可。販売所を確認"


def sender_name(report):
    user = report.submitted_by
    if user is not None:
        name = f"{user.last_name} {user.first_name}".strip()
        if name:
            return name
    return (report.person_in_charge or "").strip() or "別の人"


def sent_time(report):
    at = report.last_submitted_at or report.updated_at
    return timezone.localtime(at).strftime("%H:%M") if at else ""


def status_for(user, report):
    """report が無ければ None（だれも送っていない）。"""
    if report is None:
        return None
    if report.confirmed:
        return SentStatus(CONFIRMED, sender_name(report), sent_time(report), report.last_submitted_at)
    kind = MINE if is_report_owner(user, report) else OTHER
    return SentStatus(kind, sender_name(report), sent_time(report), report.last_submitted_at)


def keep_copy(report, user):
    """上書きする直前の見出し＋明細を控えに残す。"""
    header = model_to_dict(report)
    header["updated_at"] = report.updated_at
    return DailyReportOverwrite.objects.create(
        report=report,
        date=report.date,
        location=report.location,
        overwritten_by=user,
        header=header,
        entries=[model_to_dict(e, exclude=["report"]) for e in report.entries.all()],
        discount_lines=[model_to_dict(d, exclude=["report"]) for d in report.discount_lines.all()],
    )
