"""
【包说明】routers 目录存放按业务拆分的接口文件，一个文件对应一组 URL 前缀。

main.py 里的 from .routers import cases, projects 依赖这个包能被识别，
所以本文件不能删（哪怕内容为空）。

以后新增执行引擎接口时，在兄弟位置加 executions.py，再在 main.py 里 include 即可。
"""
