# 项目约定

- `app_runtime.py` 中的 `APP_VERSION` 是软件版本号的唯一来源。界面、日志和打包元数据使用这个值。
- 未经用户明确许可，严禁修改版本号（`APP_VERSION`）。日常修复、优化和重新打包沿用当前版本号。
- 未经用户明确许可，严禁执行 Git 提交与远程发布相关操作（包括 `git commit`、`git push`、`git tag` 以及创建、修改或删除 GitHub Release 与附件）。
