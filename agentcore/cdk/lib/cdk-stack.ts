import { AgentCoreApplication, type AgentCoreApplicationProps } from '@aws/agentcore-cdk';
import * as iam from 'aws-cdk-lib/aws-iam';
import { Stack, type StackProps } from 'aws-cdk-lib';
import { Construct } from 'constructs';

export interface AgentCoreStackProps extends StackProps {
  /** Props for the AgentCore application, produced by transformAgentCoreJson from agentcore/agentcore.json. */
  application: AgentCoreApplicationProps;
}

/**
 * The stack the AgentCore CLI deploys. Everything declared in agentcore/agentcore.json is
 * created by the AgentCoreApplication construct. Add your own resources below it and wire
 * them to your runtimes and harnesses through the application's accessors.
 */
export class AgentCoreStack extends Stack {
  public readonly application: AgentCoreApplication;

  constructor(scope: Construct, id: string, props: AgentCoreStackProps) {
    super(scope, id, props);
    this.application = new AgentCoreApplication(this, 'Application', props.application);

    const runtime = this.application.runtime('agent');
    runtime.addEnvironmentVariable('AGENTCORE_OPENAI_CREDENTIAL_PROVIDER', 'openai');
    runtime.addEnvironmentVariable('OPENAI_MODEL_ID', 'gpt-6.2-sol');
    runtime.addEnvironmentVariable('STORYPATHS_DEMO', '0');

    // Permit this Runtime to retrieve only the OpenAI key from AgentCore Identity.
    const stack = Stack.of(this);
    runtime.addEnvironmentVariable('AWS_REGION', stack.region);
    const identityArn = `arn:${stack.partition}:bedrock-agentcore:${stack.region}:${stack.account}`;
    runtime.grantPrincipal.addToPrincipalPolicy(new iam.PolicyStatement({
      actions: [
        'bedrock-agentcore:CreateWorkloadIdentity',
        'bedrock-agentcore:GetWorkloadAccessToken',
      ],
      resources: [
        `${identityArn}:workload-identity-directory/default`,
        `${identityArn}:workload-identity-directory/default/workload-identity/*`,
      ],
    }));
    runtime.grantPrincipal.addToPrincipalPolicy(new iam.PolicyStatement({
      actions: ['bedrock-agentcore:GetResourceApiKey'],
      resources: [
        `${identityArn}:workload-identity-directory/default`,
        `${identityArn}:workload-identity-directory/default/workload-identity/*`,
        `${identityArn}:token-vault/default`,
        `${identityArn}:token-vault/default/apikeycredentialprovider/openai`,
      ],
    }));
    // AgentCore Identity stores API-key credentials in Secrets Manager. The Runtime
    // execution role also needs permission to read only this provider's backing secret.
    runtime.grantPrincipal.addToPrincipalPolicy(new iam.PolicyStatement({
      actions: ['secretsmanager:GetSecretValue'],
      resources: [
        `arn:${stack.partition}:secretsmanager:${stack.region}:${stack.account}:secret:bedrock-agentcore-identity!default/apikey/openai-*`,
      ],
    }));

    // Example: give a runtime a DynamoDB table.
    //
    // import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
    // const orders = new dynamodb.Table(this, 'Orders', {
    //   partitionKey: { name: 'pk', type: dynamodb.AttributeType.STRING },
    // });
    // const checkout = this.application.runtime('checkout'); // or .harness('support')
    // checkout.grantReadWrite(orders);
    // checkout.addEnvironmentVariable('ORDERS_TABLE', orders.tableName);
  }
}
