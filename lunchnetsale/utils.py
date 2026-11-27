# lunchnetsale/utils.py
"""ビュー横断で使う小さなヘルパー。"""


def is_report_owner(user, report):
    """日計表 report が user 本人のものかを判定する。

    submitted_by が記録されていない旧データ（この欄の追加前に作られた日計表）は、
    担当者名 person_in_charge とユーザーのフルネームの一致で本人とみなす。
    これは views.py の report_message_reply 等で既に使われている運用ルールに合わせたもの。
    """
    if report.submitted_by_id is not None:
        return report.submitted_by_id == user.id
    # 手入力の担当者名は「姓 名」「姓名」「姓　名」がまざるので、空白を除いて比べる
    full_name = _no_space(f"{user.last_name}{user.first_name}")
    return bool(full_name) and _no_space(report.person_in_charge or "") == full_name


def _no_space(text):
    return "".join(text.split())
