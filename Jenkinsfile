// A dedicated, prepared multi-repository agent workspace is required.
// See docs/migration/ci-migration.md; Maven/JDK come from the agent environment.
node(env.KURA_CI_AGENT_LABEL ?: '') {
    properties([
        disableConcurrentBuilds(),
        buildDiscarder(logRotator(numToKeepStr: '10', artifactNumToKeepStr: '3'))
    ])
    stage('Checkout core') {
        dir('kura') { checkout scm }
    }
    stage('Check toolchain and workspace') {
        sh 'bash kura/tools/ci/verify-workspace.sh --check'
    }
    try {
        stage('Maven bundles and JUnit 5') {
            timeout(time: 3, unit: 'HOURS') {
                sh 'bash kura/tools/ci/verify-workspace.sh'
            }
        }
    } finally {
        stage('Publish current test reports') {
            junit testResults: 'kura/target/ci/test-reports/**/TEST-*.xml', allowEmptyResults: false
            archiveArtifacts artifacts: 'kura/target/ci/summary.json', allowEmptyArchive: false
        }
    }
    if (env.KURA_ALLURE == '1') {
        stage('Generate Allure report') {
            timeout(time: 30, unit: 'MINUTES') {
                sh 'python3 -B kura/tools/ci/allure-report.py'
                archiveArtifacts artifacts: 'kura/target/ci/allure-report/index.html', allowEmptyArchive: false
            }
        }
    }
    if (env.KURA_PMD == '1') {
        stage('Generate PMD report') {
            timeout(time: 2, unit: 'HOURS') {
                sh 'bash kura/tools/ci/pmd.sh'
                archiveArtifacts artifacts: 'kura/kura/target/pmd.xml', allowEmptyArchive: false
            }
        }
    }
    stage('Archive distributions') {
        archiveArtifacts artifacts: '**/target/**/*.deb,**/target/**/*.dp', allowEmptyArchive: false
    }
}
