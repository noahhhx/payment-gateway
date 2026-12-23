{ pkgs, ... }:

{
  languages.java = {
    enable = true;
    jdk.package = pkgs.jdk25;
    maven.enable = true;
  };

  # Maven must run on the pinned JDK, not one of its own.
  enterTest = ''
    mvn -version | grep "Java version: 25"
  '';
}
