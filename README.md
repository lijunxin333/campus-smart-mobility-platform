# 校园智慧通勤与共享出行管理平台

本项目为《高级软件体系结构》综合设计。Python 3.12、Django 5.2.19、SQLite、Django Templates、Bootstrap 和 Chart.js 组成单机可运行的分层模块化单体。校区通勤和实习实践直接显示每周时刻。五棵松与篱笆房接驳支持按日期预约、候补和自主签到。学生拼车支持发布、申请、确认、站内留言和按成员权限展示联系方式。

![课程演示时刻表](docs/screenshots/weekly.png)

## 结构

| 位置 | 职责 |
| --- | --- |
| apps/accounts、apps/catalog | 认证、角色、人员导入、校区和站点 |
| apps/shuttle、apps/carpool | 两个独立业务域，服务执行业务校验与事务 |
| apps/mobility、apps/reporting | 聚合首页、个人中心和运营数据 |
| config、templates、static | URL、设置、服务端页面和静态资源 |
| tests、各 app 的 migrations | 回归与并发测试、结构迁移 |
| media | 本地上传文件目录 |

浏览器请求进入 Django Views 与 Forms，由 Services 执行业务规则，再通过 Queries、Repositories 与 Django ORM 访问 SQLite。详见[架构与代码](docs/架构图与代码对应.md)。

## Windows 本机启动

安装 64 位 Python 3.12，从含有 manage.py 的目录打开 PowerShell。8000 被占用时可用 8128，浏览器地址使用同一端口。本项目配置用于本机演示。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe manage.py migrate --noinput
.\.venv\Scripts\python.exe manage.py seed_demo
.\.venv\Scripts\python.exe manage.py replace_campus_timetable --apply
.\.venv\Scripts\python.exe manage.py check
```

如果 Python Launcher 找不到解释器，使用已安装的 Python 3.12 解释器执行 `-m venv .venv`。初始化在全新演示库执行。随后交互式设置所需账号的独立密码：

```powershell
.\.venv\Scripts\python.exe manage.py changepassword demo_student_a
.\.venv\Scripts\python.exe manage.py changepassword demo_student_b
.\.venv\Scripts\python.exe manage.py changepassword demo_shuttle_admin
.\.venv\Scripts\python.exe manage.py changepassword demo_system_admin
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8128
```

打开[本机登录页](http://127.0.0.1:8128/login/)。两个学生账号分别操作预约和拼车，运营管理员进入 `/ops/`，系统管理员进入 `/admin/`。演示账号初始密码不可用，以上步骤由使用者设置。联系方式来自学生已登记资料，可用系统管理员的[学生批量导入](docs/personnel-import.md)为此场景准备额外的演示学生。

## 核心演示

1. 学生从侧栏打开周时刻表，检查工作日、休息日及实践专线。
2. 运营员进入接驳班次，新增临时班次，选择丰台至五棵松方向、未来日期和发车时间、50 席，预览后发布。五棵松 ¥8，篱笆房 ¥5。
3. 学生预约后，运营员在「现场签到与统计」生成现场码。发车前 30 分钟内，用学生会话打开扫码入口确认，随后核对运营统计。课堂也可通过 `configure_course_shuttles --apply --arrival-demo --minutes 20` 快速准备一趟 50 席演示班次。
4. 学生甲发布未来拼车，学生乙筛选并申请，学生甲确认，学生乙进入交流页留言。确认成员可在开放行程中查看已登记联系方式。用不同浏览器会话分别登录。

## 测试

```powershell
$env:CAMPUS_TEST_DB = Join-Path (Get-Location) ('.venv/check-' + [guid]::NewGuid().ToString('N') + '.sqlite3')
.\.venv\Scripts\python.exe manage.py test --settings=tests.file_sqlite_settings --noinput
```
