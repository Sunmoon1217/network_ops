"""开发环境：无覆盖——base 就是本环境的语义，DJANGO_ENV 不设即分发到这里。

base 会 load_dotenv 补进 envs/common.env（现场值 + 本机部署拓扑 + 凭据 *_FILE 路径），
日常改值只动这一个文件；容器侧由 compose env_file 读同一份。
"""
