"""访问者身份与合同可见范围判定。

身份来自上游 IAM（另一工单提供），本单只用可注入的 `Actor` 结构表示；
API 层从请求头解析成 `Actor` 后交给业务层。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Actor:
    """当前访问者。

    `id` 对应各表的 `created_by` / 负责人等外键；`roles` 为角色集合，
    仅用于留痕与断言，不参与下载接口的可见范围判定（判定只看人与合同的关系）。
    """

    id: str
    name: str = ""
    org_id: str = ""
    site_id: str = ""
    roles: tuple[str, ...] = ()


def can_access_contract(contract, actor: Actor) -> bool:
    """下载可见范围：仅合同负责人、其主管、会所负责人。

    `contract` 需要提供 `owner_id` / `owner_supervisor_id` / `venue_manager_id` 三个属性。
    """

    if actor is None or not actor.id:
        return False
    allowed = {contract.owner_id, contract.owner_supervisor_id, contract.venue_manager_id}
    return actor.id in allowed
