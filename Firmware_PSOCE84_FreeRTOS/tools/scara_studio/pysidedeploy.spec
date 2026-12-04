[app]

# title of your application
title = SCARAStudio

# project root directory. default = The parent directory of input_file
project_dir = .

# source file entry point path. default = main.py
input_file = launcher.py

# directory where deployment output is generated
exec_directory = deployment

# path to the project file relative to project_dir
project_file = 

# Relative Windows application icon, also used by Nuitka for the executable resource.
icon = src/scara_studio/data/scara_studio.ico

[python]

# python path; the build launcher invokes pyside6-deploy with the project venv Python
python_path =

# python packages to install
packages = Nuitka==4.1.1

# buildozer = for deploying Android application
android_packages = buildozer==1.5.0,cython==0.29.33

[qt]

# paths to required qml files. comma separated
# normally all the qml files required by the project are added automatically
# design studio projects include the qml files using qt resources
qml_files = 

# excluded qml plugin binaries
excluded_qml_plugins = 

# qt modules used. comma separated
modules = Core,Gui,Widgets

# qt plugins used by the application. only relevant for desktop deployment
# for qt plugins used in android application see [android][plugins]
plugins = generic,iconengines,imageformats,platforminputcontexts,platforms,styles

[android]

# path to pyside wheel
wheel_pyside = 

# path to shiboken wheel
wheel_shiboken = 

# plugins to be copied to libs folder of the packaged application. comma separated
plugins = 

[nuitka]

# usage description for permissions requested by the app as found in the info.plist file
# of the app bundle. comma separated
# eg = extra_args = --show-modules --follow-stdlib
macos.permissions = 

# mode of using nuitka. accepts standalone or onefile. default = onefile
mode = standalone

# specify any extra nuitka arguments
extra_args = --quiet --windows-console-mode=disable --noinclude-qt-translations --include-package-data=scara_studio.data --include-data-dir=src/scara_studio/ui/icons/industrial=scara_studio/ui/icons/industrial --output-filename=SCARAStudio.exe

[buildozer]

# build mode
# possible values = ["aarch64", "armv7a", "i686", "x86_64"]
# release creates a .aab, while debug creates a .apk
mode = debug

# path to pyside6 and shiboken6 recipe dir
recipe_dir = 

# path to extra qt android .jar files to be loaded by the application
jars_dir = 

# if empty, uses default ndk path downloaded by buildozer
ndk_path = 

# if empty, uses default sdk path downloaded by buildozer
sdk_path = 

# other libraries to be loaded at app startup. comma separated.
local_libs = 

# architecture of deployed platform
arch = 

