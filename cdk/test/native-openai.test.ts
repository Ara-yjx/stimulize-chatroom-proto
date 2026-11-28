import { App, Stack, aws_lambda as lambda } from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import { configureNativeOpenAI } from "../lib/native-openai";

const secretArn = "arn:aws:secretsmanager:us-east-2:123456789012:secret:dev-key-aaaaaa";
const topicArn = "arn:aws:sns:us-east-2:123456789012:dev-spend";
function make(context: Record<string,string>, owner: boolean) {
  const app = new App({context});
  const stack = new Stack(app, "Test");
  const fn = new lambda.Function(stack, "Fn", {runtime: lambda.Runtime.PYTHON_3_12,
    handler: "index.handler", code: lambda.Code.fromInline("def handler(e,c): pass")});
  configureNativeOpenAI(stack, fn, owner);
  return Template.fromStack(stack);
}

test("enable and stop both workers, but notify only once across the environment", () => {
  const context = {openaiApiKeySecretArn:secretArn, nativeOpenaiDisabled:"true",
    openaiUsageEnvironment:"acceptance", openaiDailyAlarmUsd:"2.5", openaiAlarmTopicArn:topicArn};
  for (const owner of [true, false]) {
    const t = make(context, owner);
    t.hasResourceProperties("AWS::Lambda::Function", {Environment:{Variables:Match.objectLike({
      OPENAI_API_KEY_SECRET_ARN:secretArn, NATIVE_OPENAI_DISABLED:"true", OPENAI_USAGE_ENVIRONMENT:"acceptance",
    })}});
    t.resourceCountIs("AWS::CloudWatch::Alarm", owner ? 1 : 0);
    if (owner) t.hasResourceProperties("AWS::CloudWatch::Alarm", {Threshold:2.5, Period:86400,
      Statistic:"Sum", AlarmActions:[topicArn], Dimensions:[{Name:"Environment",Value:"acceptance"}]});
  }
});
test("default needs no native secret; incomplete alerts cannot silently drop notifications", () => {
  make({}, true).resourceCountIs("AWS::CloudWatch::Alarm", 0);
  expect(() => make({openaiApiKeySecretArn:secretArn,openaiDailyAlarmUsd:"1"},true)).toThrow("SNS topic");
});
