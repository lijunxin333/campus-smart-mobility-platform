# 文件用途：模板角色上下文
# 所属模块：用户管理
# 架构层次：表示层
# 主要职责：把当前活跃用户的角色组名称注入模板，供导航和页面入口按角色展示。

def campus_roles(request):
    actor = request.user
    if not actor.is_authenticated or not actor.is_active:
        return {"campus_roles": ()}
    return {"campus_roles": tuple(actor.groups.values_list("name", flat=True))}
