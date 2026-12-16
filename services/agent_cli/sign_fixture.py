"""Built-in fictional records for the offline sign report."""

from datetime import date, timedelta

from .sign_modules import leaf


class MemoryBaseline:
    def __init__(self, project, baseline=None, conclusions=None):
        self.project = project
        self.baseline = baseline
        self._conclusions = dict(conclusions or {})

    def snapshot_dates(self, project):
        return [self.baseline.data_date] if self.baseline and project == self.project else []

    def snapshot_scope(self, project, day):
        return {"kind": "all"} if day in self.snapshot_dates(project) else None

    def snapshot_rows(self, projects, day):
        return self.baseline.records if any(day in self.snapshot_dates(project) for project in projects) else []

    def conclusions(self, projects):
        if not self._conclusions:
            return {}
        return {project: dict(self._conclusions) for project in projects if project == self.project}


def fixture(day):
    rules, service = leaf("rules"), leaf("service")
    project = "DEMO-A"
    applied = day - timedelta(days=min(17, (day - date.min).days))

    def row(serial, *, signed=0, required=2, model=project, person="演示乙"):
        return {
            "流水单号": serial, "项目/车型": model, "部门": "车身科", "申请人": "演示甲",
            "申请日期": applied.isoformat(), "零件号": f"DEMO-P-{serial}",
            "零件名称": "演示支架", "应签人数": required, "已签人数": signed,
            "未签人数": required - signed, "状态": "已完成" if signed == required else "审批中",
            "车身": f"{person}(未签)" if signed < required else person,
            "总体工程": "演示丙(未签)" if signed < required else "演示丙",
            "设计工程师": "演示丁(未签)" if signed < required else "演示丁",
            "待审批人员": f"{person}、演示丙、演示丁" if signed < required else "",
            "加签人员": "演示戊(未签)" if required == 3 else "",
        }

    returned = {**row("DEMO-03", signed=1), "设计工程师": "演示丁", "待审批人员": "演示丁"}
    add_sign = {**row("DEMO-01", required=3), "待审批人员": "演示乙、演示丙、演示丁、演示戊"}
    source = service.SourceData([
        add_sign, row("DEMO-02", signed=2), returned, row("DEMO-01", model="DEMO-B", person="演示隔离"),
    ], None, day)
    baseline = service.SourceData([
        row("DEMO-01", signed=1), row("DEMO-02"), row("DEMO-04"),
        row("DEMO-01", model="DEMO-B", person="演示隔离"),
    ], None, day - timedelta(days=1))
    effective = service.Effective(
        rules.Roster([("演示甲", "车身科"), ("演示乙", "车身科"), ("演示丁", "车身科")]),
        [], rules.Vocabulary(),
    )
    return source, MemoryBaseline(project, baseline), effective
