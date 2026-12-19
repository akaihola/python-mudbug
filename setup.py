import sys

from mudbug import __version__ as VERSION

modules = ['mudbug.mdbreader', 'mudbug.mdbobjects']
options = {}
if sys.version_info[0] == 2:  # noqa: UP036 - the table API requires Python 2.7
    # Keep the table reader installable with just the standard library.
    from distutils.core import setup

    # Avoid copying stale Python 3 files from a previous wheel build.
    options['options'] = {'build': {'build_base': 'build/py2'}}
else:
    from setuptools import setup

    modules.extend(['mudbug._access', 'mudbug.layouts', 'mudbug.vba'])
    options['python_requires'] = '>=3.10'
    options['extras_require'] = {
        'layouts': ['olefile>=0.47'],
        'vba': ['olefile>=0.47', 'oletools==0.60.2'],
    }

setup(
    name='mudbug',
    author='Antti Kaihola',
    author_email='akaihol+mudbug@ambitone.com',
    version=VERSION,
    url='https://github.com/akaihola/python-mudbug',
    py_modules=modules,
    description='MS Access JET engine MDB file helpers',
    classifiers=[
        'License :: OSI Approved :: BSD License',
        'Programming Language :: Python'
    ],
    **options
)
