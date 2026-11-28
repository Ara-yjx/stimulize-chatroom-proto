import {
  Duration, Stack, aws_cloudwatch as cw, aws_cloudwatch_actions as actions,
  aws_lambda as lambda, aws_secretsmanager as secrets, aws_sns as sns,
} from "aws-cdk-lib";

/** Both workers emit to the same explicitly named environment. Create one alarm, not one per worker. */
export function configureNativeOpenAI(stack: Stack, fn: lambda.Function, alarmOwner = false): void {
  const ctx = (key: string) => stack.node.tryGetContext(key);
  const arn = ctx("openaiApiKeySecretArn");
  if (!arn) return;
  const secret = secrets.Secret.fromSecretCompleteArn(stack, "OpenAIKey", arn);
  secret.grantRead(fn);
  fn.addEnvironment("OPENAI_API_KEY_SECRET_ARN", secret.secretArn);
  const disabled = String(ctx("nativeOpenaiDisabled") ?? false);
  if (!["true", "false"].includes(disabled)) throw new Error("nativeOpenaiDisabled must be true or false");
  fn.addEnvironment("NATIVE_OPENAI_DISABLED", disabled);
  const env = ctx("openaiUsageEnvironment");
  if (env) fn.addEnvironment("OPENAI_USAGE_ENVIRONMENT", env);
  const usd = ctx("openaiDailyAlarmUsd");
  const topic = ctx("openaiAlarmTopicArn");
  if (usd === undefined && !topic) return;
  if (!env || !topic || !Number.isFinite(Number(usd)) || Number(usd) <= 0) {
    throw new Error("OpenAI cost alarm requires environment, positive daily USD threshold and SNS topic ARN");
  }
  if (alarmOwner) {
    const alarm = new cw.Alarm(stack, "OpenAIEstimatedSpend", {
      metric: new cw.Metric({ namespace: "Stimulize/Inference", metricName: "OpenAIEstimatedUSD",
        dimensionsMap: { Environment: env }, statistic: "Sum", period: Duration.days(1) }),
      threshold: Number(usd), evaluationPeriods: 1, treatMissingData: cw.TreatMissingData.NOT_BREACHING,
    });
    alarm.addAlarmAction(new actions.SnsAction(sns.Topic.fromTopicArn(stack, "SpendNotifications", topic)));
  }
}
